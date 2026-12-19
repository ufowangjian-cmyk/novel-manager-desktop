// ============================================
// autopager.js - 滚到底无缝加载下一页/下一章（AutoPager 式连读）
// 依赖：common.js, reader-core.js, reader-viewer.js, reader-ui.js
// 使用场景：read_chapter.html
//
// 两个开关（偏好存 localStorage，本机版无用户体系）：
//   reader_auto_next_page    = 分页内滚到底续读（章内换页），默认开
//   reader_auto_next_chapter = 章末也自动续读到下一章，默认关
//
// 原理：预加载距离内 fetch 下一页 URL（带 autoload=1，后端不写进度），
//       DOMParser 解析后取正文 .content-line 追加到当前 #readingContent，
//       再对新节点重跑本机版转换链（就地 in-place，不重建 DOM），
//       用户真正读到某页时 POST /api/report_reading_page 上报页码。
// ============================================
(function () {
    'use strict';

    var PRELOAD_DISTANCE = 1200;   // 距底部多少像素开始预加载
    var COOLDOWN_MS = 900;         // 两次加载冷却，防图片加载导致高度变化反复触发

    var autoNextPage = true;       // 分页内续读开关
    var autoNextChapter = false;   // 章节间续读开关
    var loading = false;
    var lastLoadAt = 0;
    var seenUrls = {};
    var statusEl = null;
    var statusTimer = null;
    // 自维护"下一个目标"，不修改底栏 DOM（改底栏会和原始链接打架导致循环）
    // {url, type, skipped}  type: 'page' | 'chapter' | null（到底）
    var nextTarget = null;
    var exhausted = false;         // 已到全书末尾，停止一切加载
    // 位置映射：按 DOM 顺序，每段记录 {count, page, chapterIndex, totalChapters, totalPages}
    // 本机版转换是 in-place 不会重建节点，这里沿用统一结构方便维护。
    var segments = [];

    function getAppData() {
        return document.getElementById('app-data')?.dataset || {};
    }
    function isNext(label, el) {
        var t = (el.title || '') + ' ' + (el.getAttribute('aria-label') || '');
        return t.indexOf(label) >= 0;
    }

    // 从底栏 DOM 读出初始的"下一个目标"（只在 init 时用一次）
    function readInitialTarget(initialSkipped) {
        var page = null, chapter = null;
        var pageLinks = document.querySelectorAll('.bottom-bar a.chapter-switch-btn.page-nav');
        for (var i = 0; i < pageLinks.length; i++) {
            if (isNext('下一页', pageLinks[i])) { page = pageLinks[i]; break; }
        }
        var chLinks = document.querySelectorAll('.bottom-bar a.chapter-switch-btn.chapter-nav');
        for (var j = 0; j < chLinks.length; j++) {
            if (isNext('下一章', chLinks[j])) { chapter = chLinks[j]; break; }
        }
        if (page) return { url: page.getAttribute('href'), type: 'page', skipped: [] };
        if (chapter) return { url: chapter.getAttribute('href'), type: 'chapter', skipped: initialSkipped || [] };
        return null;
    }

    // 当前开关是否允许加载 nextTarget
    function targetAllowed() {
        if (!nextTarget || exhausted) return false;
        if (nextTarget.type === 'page') return autoNextPage;
        if (nextTarget.type === 'chapter') return autoNextChapter;
        return false;
    }

    function showStatus(text, autoHideMs) {
        if (!statusEl) return;
        statusEl.textContent = text;
        statusEl.hidden = false;
        if (statusTimer) clearTimeout(statusTimer);
        if (autoHideMs) statusTimer = setTimeout(function () { statusEl.hidden = true; }, autoHideMs);
    }
    function hideStatus() {
        if (!statusEl) return;
        if (statusTimer) clearTimeout(statusTimer);
        statusEl.hidden = true;
    }

    // 本机版内容转换：与 read_chapter.html 内联初始化完全同序，只对新节点跑。
    // 不能全局重跑——本机版转换没有"跳过已转换"保护，会二次包裹 span。
    function convertNewNodes(nodes) {
        nodes.forEach(function (node) {
            if (!node.classList || !node.classList.contains('content-line')) return;
            var text = node.innerHTML;
            var originalText = text;
            if (typeof convertLocalImages === 'function') { text = convertLocalImages(text); }
            if (typeof convertLocalVideos === 'function') { text = convertLocalVideos(text); }
            if (typeof convertLocalAudios === 'function') { text = convertLocalAudios(text); }
            if (typeof convertImageLinks === 'function') { text = convertImageLinks(text); }
            if (typeof convertTextEmoji === 'function') { text = convertTextEmoji(text); }
            if (typeof highlightQuotesAndBrackets === 'function') { text = highlightQuotesAndBrackets(text); }
            if (typeof convertEndingMark === 'function') { text = convertEndingMark(text); }
            if (text !== originalText) node.innerHTML = text;
        });
    }

    function postProcess(nodes) {
        convertNewNodes(nodes);

        var content = document.getElementById('readingContent');
        if (typeof groupConsecutiveImages === 'function') {
            try { groupConsecutiveImages(content, window.readerCfgGalleryMin); } catch (e) {}
        }
        // 追加段的行引用必须在这里补建（2026-12-19 修）：
        // segments 里新段的 lines 是空的，只有 rebuildLineRefs 会填。
        // 原来只在 init 里调过一次，于是 loadNext 里取锚点
        // lastSeg.lines[0] 永远是 undefined，跨章分隔装饰走兜底 appendChild
        // 落到新章末尾 —— 表现为「第1→2章之间没有分隔符，第2章之后才有」
        // （分隔符整体晚一章）。reportCurrentPage 也因此只认第一段，
        // 后面读到的页码不上报。NAS 版 postProcess 里就有这一句，本机版漏了。
        // 放在画廊归组之后：归组会搬走/移除图片行，此时建映射才和真实 DOM 一致。
        rebuildLineRefs();
        if (typeof styleChapterTitles === 'function') {
            try { styleChapterTitles(); } catch (e) {}
        }
        if (typeof initViewerJS === 'function') {
            setTimeout(function () {
                try { initViewerJS('#readingContent'); } catch (e) {}
            }, 200);
        }
        // 字体：新节点需要重跑才能套上「分元素字体 / 正文字体 / 字号」。
        // 它只设置内联 style、不重建 DOM，安全。
        if (typeof applySavedFontSettings === 'function') {
            try { applySavedFontSettings(); } catch (e) { console.error('[无缝续读] 字体应用失败:', e); }
        }
    }

    // 解析 HTML：正文节点 + 位置信息 + 底栏下一个链接
    function parsePage(html) {
        var doc;
        try { doc = new DOMParser().parseFromString(html, 'text/html'); }
        catch (e) { return null; }
        var newContent = doc.getElementById('readingContent');
        if (!newContent) return null;
        var nodes = [];
        var children = newContent.childNodes;
        for (var i = 0; i < children.length; i++) {
            if (children[i].nodeType === 1) nodes.push(document.importNode(children[i], true));
        }
        if (!nodes.length) return null;

        var app = doc.getElementById('app-data')?.dataset || {};
        // 下一页链接（页内）
        var nextHref = null;
        var pageLinks = doc.querySelectorAll('.bottom-bar a.chapter-switch-btn.page-nav');
        for (var p = 0; p < pageLinks.length; p++) {
            if (isNext('下一页', pageLinks[p])) { nextHref = pageLinks[p].getAttribute('href'); break; }
        }
        // 下一章链接（章末）
        var nextChapterHref = null;
        var chLinks = doc.querySelectorAll('.bottom-bar a.chapter-switch-btn.chapter-nav');
        for (var c = 0; c < chLinks.length; c++) {
            if (isNext('下一章', chLinks[c])) { nextChapterHref = chLinks[c].getAttribute('href'); break; }
        }
        var indicator = doc.querySelector('.page-indicator');

        return {
            nodes: nodes,
            page: parseInt(app.page, 10) || 1,
            totalPages: parseInt(app.totalPages, 10) || 0,
            chapterIndex: app.chapterIndex === '' ? null : parseInt(app.chapterIndex, 10),
            totalChapters: parseInt(app.totalChapters, 10) || 0,
            hasContent: app.hasContent !== 'false',
            // 翻页链路会跳过 is_empty 章节，这里是当前页→下一章之间被跳过的标题
            skippedEmpty: (app.skippedEmpty || '').split('|').filter(Boolean),
            nextHref: nextHref,
            nextChapterHref: nextChapterHref,
            indicator: indicator ? indicator.textContent : '',
            title: doc.title || '',
            doc: doc
        };
    }

    // 用新页解析出的链接推进 nextTarget（纯状态，不碰底栏 DOM）
    function advanceTarget(result) {
        if (result.nextHref && result.nextHref !== '#') {
            nextTarget = { url: result.nextHref, type: 'page', skipped: [] };
        } else if (result.nextChapterHref && result.nextChapterHref !== '#') {
            // 跨章目标带上被跳过的空章节标题，加载时插提示
            nextTarget = { url: result.nextChapterHref, type: 'chapter', skipped: result.skippedEmpty };
        } else {
            nextTarget = null;
            exhausted = true;   // 真到全书末尾，锁死不再加载
        }
    }

    // 重建 segments → DOM 映射：按当前 .content-line 顺序给每段分配 el 列表
    function rebuildLineRefs() {
        var lines = document.querySelectorAll('#readingContent .content-line');
        var idx = 0;
        segments.forEach(function (seg) {
            seg.lines = [];
            for (var k = 0; k < seg.count && idx < lines.length; k++, idx++) {
                seg.lines.push(lines[idx]);
            }
        });
    }

    // 上报真实阅读到的位置（页 + 章节）
    function reportCurrentPage() {
        if (!segments.length) return;
        var threshold = window.innerHeight * 0.45;
        var best = null;
        for (var s = 0; s < segments.length && !best; s++) {
            var seg = segments[s];
            if (!seg.lines) continue;
            for (var i = 0; i < seg.lines.length; i++) {
                var rect = seg.lines[i].getBoundingClientRect();
                if (rect.top <= threshold && rect.bottom >= 0) { best = seg; break; }
            }
        }
        if (!best) return;
        var sig = best.page + '|' + best.chapterIndex;
        if (reportCurrentPage.lastSig === sig) return;
        reportCurrentPage.lastSig = sig;

        var app = getAppData();
        var payload = { file_path: app.filePath || '', page: best.page };
        if (best.chapterIndex !== null && !isNaN(best.chapterIndex)) {
            payload.chapter_index = best.chapterIndex;
            payload.total_chapters = best.totalChapters;
        }
        if (best.totalPages) payload.total_pages = best.totalPages;
        fetch('/api/report_reading_page', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        }).catch(function () {});
    }

    function loadNext() {
        if (loading || exhausted) return;
        if (Date.now() - lastLoadAt < COOLDOWN_MS) return;

        if (!nextTarget || !targetAllowed()) {
            // 有目标但开关关着：区分提示，别误报"读完全书"
            if (nextTarget && nextTarget.type === 'page' && !autoNextPage) return;
            if (nextTarget && nextTarget.type === 'chapter' && !autoNextChapter) {
                showStatus('本章已读完 · 开启「章节也自动续读」可继续', 3000);
            } else if (!nextTarget) {
                showStatus('已读完全书', 2500);
            }
            return;
        }
        var href = nextTarget.url;
        if (!href || href === '#' || seenUrls[href]) return;

        loading = true;
        lastLoadAt = Date.now();
        seenUrls[href] = true;
        showStatus(nextTarget.type === 'chapter' ? '正在加载下一章…' : '正在加载下一页…');

        var url = href + (href.indexOf('?') >= 0 ? '&' : '?') + 'autoload=1';
        fetch(url, { credentials: 'same-origin' })
            .then(function (r) {
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.text();
            })
            .then(function (html) {
                var result = parsePage(html);
                if (!result) throw new Error('未找到正文节点');

                var content = document.getElementById('readingContent');
                var addedLines = 0;
                // 跨章提示信息先记下，postProcess 之后再插（位置与防抹逻辑见下）
                var skipTipText = (nextTarget && nextTarget.type === 'chapter' &&
                                   nextTarget.skipped && nextTarget.skipped.length)
                    ? '── 跳过空章节 ' + nextTarget.skipped.map(function (s) { return '「' + s + '」'; }).join('') + ' ──'
                    : null;
                var blankTipText = !result.hasContent ? '── 本章为分隔标题，无正文 ──' : null;
                // 本次加载是否跨章（advanceTarget 会更新 nextTarget，故先记下）
                var isChapterJump = !!(nextTarget && nextTarget.type === 'chapter');

                result.nodes.forEach(function (node) {
                    content.appendChild(node);
                    if (node.classList && node.classList.contains('content-line')) {
                        addedLines++;
                    }
                });
                segments.push({
                    count: addedLines,
                    page: result.page,
                    chapterIndex: result.chapterIndex,
                    totalChapters: result.totalChapters,
                    totalPages: result.totalPages,
                    lines: []
                });

                advanceTarget(result);

                // 地址栏跟随最新加载页（href 不带 autoload 标记）：
                // 刷新后服务端直接从这一页渲染并照常写进度，进度不丢。
                try { history.replaceState(null, '', href); } catch (e) {}
                if (result.title) document.title = result.title;

                var indicator = document.querySelector('.page-indicator');
                if (indicator && result.indicator) indicator.textContent = result.indicator;

                postProcess(result.nodes);
                // 分隔装饰与提示行插在新段第一行之前（夹在上一章末尾与新章开头之间）
                var lastSeg = segments[segments.length - 1];
                var anchor = lastSeg && lastSeg.lines && lastSeg.lines[0];
                function insertBeforeAnchor(el) {
                    if (anchor && anchor.parentNode === content) content.insertBefore(el, anchor);
                    else content.appendChild(el);   // 兜底
                }
                // 跨章分隔装饰：让章节切换有明显的视觉断点（在空章节提示之上）
                if (isChapterJump) {
                    var divider = document.createElement('div');
                    divider.className = 'autoload-chapter-divider';
                    divider.innerHTML = '<span class="acd-line"></span>' +
                        '<span class="acd-mark" aria-hidden="true">❖</span>' +
                        '<span class="acd-line"></span>';
                    insertBeforeAnchor(divider);
                }
                if (skipTipText || blankTipText) {
                    var tip = document.createElement('div');
                    tip.className = 'autoload-chapter-blank';
                    tip.textContent = skipTipText || blankTipText;
                    insertBeforeAnchor(tip);
                }
                hideStatus();
            })
            .catch(function (err) {
                console.error('[无缝续读] 加载失败:', err);
                showStatus('加载失败，请检查网络后重试', 2500);
                seenUrls[href] = false;
            })
            .finally(function () { loading = false; });
    }

    function onScroll() {
        reportCurrentPage();
        if (!autoNextPage && !autoNextChapter) return;
        var docEl = document.documentElement;
        var scrollTop = window.scrollY || docEl.scrollTop || 0;
        var viewportH = window.innerHeight || docEl.clientHeight;
        var remaining = docEl.scrollHeight - (scrollTop + viewportH);
        if (remaining <= PRELOAD_DISTANCE) loadNext();
    }

    function applySwitch(btn, value) {
        if (!btn) return;
        btn.classList.toggle('on', !!value);
        btn.setAttribute('aria-checked', value ? 'true' : 'false');
    }

    // 保存开关到全局 CONFIG（与配置页同一份存储）；common.js 的 fetch hook 自动带 CSRF
    function savePreference(key, value) {
        var payload = {};
        payload[key] = value;
        return fetch('/config/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        }).catch(function (err) { console.error('保存续读开关失败:', err); });
    }

    window.toggleAutoNextPage = function (btn) {
        autoNextPage = !btn.classList.contains('on');
        applySwitch(btn, autoNextPage);
        savePreference('auto_next_page', autoNextPage);
        showStatus(autoNextPage ? '已开启分页内续读' : '已关闭分页内续读', 1500);
        if (autoNextPage) onScroll(); else hideStatus();
    };
    window.toggleAutoNextChapter = function (btn) {
        autoNextChapter = !btn.classList.contains('on');
        applySwitch(btn, autoNextChapter);
        savePreference('auto_next_chapter', autoNextChapter);
        showStatus(autoNextChapter ? '已开启章节也续读' : '已关闭章节也续读', 1500);
        if (autoNextChapter) onScroll(); else hideStatus();
    };

    function init() {
        var app = getAppData();
        // 偏好存全局 CONFIG（配置页「阅读体验」与阅读页抽屉共用），经 app-data 注入
        autoNextPage = app.autoNextPage !== 'false';          // 默认开
        autoNextChapter = app.autoNextChapter === 'true';     // 默认关
        statusEl = document.getElementById('autoloadStatus');
        // 模板里开关初始状态是硬编码的，按 CONFIG 实际值校正
        applySwitch(document.getElementById('setAutoNextPage'), autoNextPage);
        applySwitch(document.getElementById('setAutoNextChapter'), autoNextChapter);

        var firstPage = parseInt(app.page, 10) || 1;
        var ci = app.chapterIndex === '' ? null : parseInt(app.chapterIndex, 10);
        var tc = parseInt(app.totalChapters, 10) || 0;
        var content = document.getElementById('readingContent');
        var firstCount = content ? content.querySelectorAll('.content-line').length : 0;
        segments.push({
            count: firstCount,
            page: firstPage,
            chapterIndex: ci,
            totalChapters: tc,
            totalPages: parseInt(app.totalPages, 10) || 0,
            lines: []
        });
        rebuildLineRefs();
        reportCurrentPage.lastSig = null;
        var initialSkipped = (app.skippedEmpty || '').split('|').filter(Boolean);
        nextTarget = readInitialTarget(initialSkipped);
        exhausted = !nextTarget;
        window.addEventListener('scroll', onScroll, { passive: true });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();

    window.autopagerDebug = {
        get autoNextPage() { return autoNextPage; },
        get autoNextChapter() { return autoNextChapter; },
        get nextTarget() { return nextTarget; },
        get exhausted() { return exhausted; },
        loadNext: loadNext,
        get loadedPages() {
            var pages = {};
            segments.forEach(function (x) { pages[x.page] = (pages[x.page] || 0) + x.count; });
            return pages;
        }
    };
})();
