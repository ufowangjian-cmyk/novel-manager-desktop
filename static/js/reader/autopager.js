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
    // {url, type}  type: 'page' | 'chapter' | null（到底）
    var nextTarget = null;
    var exhausted = false;         // 已到全书末尾，停止一切加载
    // 位置映射：按 DOM 顺序，每段记录 {count, page, chapterIndex, totalChapters, totalPages, lines}
    // lines 直接持有追加时的 .content-line 元素引用：转换链是 in-place 的、不重建节点；
    // 画廊分组（groupConsecutiveImages）会删掉整行节点，用 isConnected 剔除即可。
    // count 只作统计（autopagerDebug.loadedPages），不再参与映射。
    var segments = [];

    function getAppData() {
        return document.getElementById('app-data')?.dataset || {};
    }
    function isNext(label, el) {
        var t = (el.title || '') + ' ' + (el.getAttribute('aria-label') || '');
        return t.indexOf(label) >= 0;
    }

    // 从底栏 DOM 读出初始的"下一个目标"（只在 init 时用一次）
    function readInitialTarget() {
        var page = null, chapter = null;
        var pageLinks = document.querySelectorAll('.bottom-bar a.chapter-switch-btn.page-nav');
        for (var i = 0; i < pageLinks.length; i++) {
            if (isNext('下一页', pageLinks[i])) { page = pageLinks[i]; break; }
        }
        var chLinks = document.querySelectorAll('.bottom-bar a.chapter-switch-btn.chapter-nav');
        for (var j = 0; j < chLinks.length; j++) {
            if (isNext('下一章', chLinks[j])) { chapter = chLinks[j]; break; }
        }
        if (page) return { url: page.getAttribute('href'), type: 'page' };
        if (chapter) return { url: chapter.getAttribute('href'), type: 'chapter' };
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

    // 内容转换：直接复用 reader-core.js 的 convertAllTextEmoji（2026-12-23 对齐 Docker 版）。
    // 它按 data-converted 标记只处理未转换的行，天然幂等 ——
    // 所以这里不再需要复制一条转换链，也不必担心二次包裹 span。
    // 调用点在 appendChild 之后，新追加的行已经在 DOM 里，能被正常捡到。
    function convertNewNodes(nodes) {
        if (typeof convertAllTextEmoji === 'function') convertAllTextEmoji();
    }

    function postProcess(nodes) {
        convertNewNodes(nodes);

        var content = document.getElementById('readingContent');
        if (typeof groupConsecutiveImages === 'function') {
            try { groupConsecutiveImages(content, window.readerCfgGalleryMin); } catch (e) {}
        }
        // 画廊分组会把整行 .content-line 搬进画廊并删除原节点，
        // 分组之后剔除失效引用，上报才不会定位到错误的段。
        // （历史：2026-12-19 曾修过「新段 lines 为空导致分隔符晚一章、
        // 后续页码不上报」；现在 loadNext/init 直接持有行引用，不再有该问题。）
        pruneLineRefs();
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

    // ============================================
    // 外部翻页脚本兜底（2026-12-25）
    // 浏览器扩展（脚本猫 / 篡改猴）里的自动翻页脚本自己 fetch 下一页后，
    // 把「原始 HTML」直接插进页面，不会走本页渲染链 ——
    // 于是第二页起没有引号/括号高亮、没有表情图，容器外的行连字号/行高都拿不到。
    // 这里用 MutationObserver 兜住「任何位置新增的 .content-line」，就地补跑转换链。
    // 幂等：只碰没有 data-converted 的行，自己追加的段落已经标过，不会被重复处理。
    // 注意：这里只补渲染，不管翻页；两套翻页同时开着仍可能重复追加同一页，
    // 建议「页面自带分页内续读」和「脚本翻页」二选一。
    // ============================================
    var foreignScheduled = false;

    function convertForeignLines() {
        foreignScheduled = false;
        var lines = document.querySelectorAll('.content-line:not([data-converted])');
        if (lines.length === 0) return;

        var ref = document.querySelector('.reading-content');
        var refStyle = ref ? window.getComputedStyle(ref) : null;

        for (var i = 0; i < lines.length; i++) {
            var line = lines[i];

            // 插在 .reading-content 之外的行继承不到字号/行高/首行缩进变量所在层，
            // 按当前正文字号、行高补内联样式（不改结构、不搬节点）
            if (refStyle && !line.closest('.reading-content')) {
                line.style.fontSize = refStyle.fontSize;
                line.style.lineHeight = refStyle.lineHeight;
            }

            // 分隔符行：无可转换文本，只补标记
            if (line.hasAttribute('data-type')) {
                line.dataset.converted = '1';
                continue;
            }

            // 转换链与 reader-core.js 的 convertAllTextEmoji 完全同序
            var html = line.innerHTML;
            var before = html;
            if (typeof convertLocalImages === 'function') html = convertLocalImages(html);
            if (typeof convertLocalVideos === 'function') html = convertLocalVideos(html);
            if (typeof convertLocalAudios === 'function') html = convertLocalAudios(html);
            if (typeof convertImageLinks === 'function') html = convertImageLinks(html);
            if (typeof convertTextEmoji === 'function') html = convertTextEmoji(html);
            if (typeof highlightQuotesAndBrackets === 'function') html = highlightQuotesAndBrackets(html);
            if (typeof convertEndingMark === 'function') html = convertEndingMark(html);

            if (html !== before) line.innerHTML = html;
            line.dataset.converted = '1';
        }
    }

    // 新增节点里是否带 .content-line（本身是，或内部含）
    function hasContentLine(nodes) {
        for (var i = 0; i < nodes.length; i++) {
            var n = nodes[i];
            if (!n || n.nodeType !== 1) continue;
            if (n.classList && n.classList.contains('content-line')) return true;
            if (n.querySelector && n.querySelector('.content-line')) return true;
        }
        return false;
    }

    function initForeignObserver() {
        if (!window.MutationObserver) return;
        new MutationObserver(function (mutations) {
            if (foreignScheduled) return;
            for (var i = 0; i < mutations.length; i++) {
                if (hasContentLine(mutations[i].addedNodes)) {
                    foreignScheduled = true;
                    setTimeout(convertForeignLines, 0);
                    return;
                }
            }
        }).observe(document.body, { childList: true, subtree: true });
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
            nextTarget = { url: result.nextHref, type: 'page' };
        } else if (result.nextChapterHref && result.nextChapterHref !== '#') {
            nextTarget = { url: result.nextChapterHref, type: 'chapter' };
        } else {
            nextTarget = null;
            exhausted = true;   // 真到全书末尾，锁死不再加载
        }
    }

    // 文末区块（相似书籍 / 返回列表按钮）渲染在 #readingContent 容器之外，
    // 无缝续读只追加正文行，不会带上它们。真正读到全书最后一页时，把末页
    // HTML 里的这些区块导入、挂到正文容器之后；否则自动翻到底会看不到推荐
    // 和回列表出口（手动整页刷新走服务端渲染，本来就有）。
    function mountEndBlocks(doc) {
        if (!doc) return;
        var host = document.getElementById('contentWrapper');
        if (!host || !host.parentNode) return;
        // 先清掉可能已存在的文末区块，防止边界重复挂载
        document.querySelectorAll('.similar-card, .back-to-list-wrapper').forEach(function (el) {
            el.remove();
        });
        // 按文档顺序插入：相似书籍在前、返回列表按钮在后
        ['.similar-card', '.back-to-list-wrapper'].forEach(function (sel) {
            var src = doc.querySelector(sel);
            if (src) {
                host.parentNode.insertBefore(document.importNode(src, true), host.nextSibling);
            }
        });
    }

    // 剔除已脱离 DOM 的行引用（画廊分组会删除整行节点）。
    // 不再按行数重排映射：转换链 in-place 不重建节点，直接引用天然正确；
    // 按 count 重排反而会在画廊删行后把后一段的行错配给前一段。
    function pruneLineRefs() {
        segments.forEach(function (seg) {
            if (!seg.lines) return;
            seg.lines = seg.lines.filter(function (el) { return el.isConnected; });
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
                // 隐藏 / 尚未剔除的已移除行：rect 全 0 会误命中判定条件，跳过
                if (rect.width === 0 && rect.height === 0) continue;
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
                var segLines = [];
                // 本次加载是否跨章（advanceTarget 会更新 nextTarget，故先记下）
                var isChapterJump = !!(nextTarget && nextTarget.type === 'chapter');

                result.nodes.forEach(function (node) {
                    content.appendChild(node);
                    if (node.classList && node.classList.contains('content-line')) {
                        addedLines++;
                        segLines.push(node);
                    }
                });
                // 记录这一段来自哪一页/哪一章，lines 直接持有本段行节点引用
                segments.push({
                    count: addedLines,
                    page: result.page,
                    chapterIndex: result.chapterIndex,
                    totalChapters: result.totalChapters,
                    totalPages: result.totalPages,
                    lines: segLines
                });

                advanceTarget(result);

                // 已到全书末尾：把末页的相似书籍 / 返回列表按钮挂到正文容器之后
                if (exhausted) mountEndBlocks(result.doc);

                // 地址栏跟随最新加载页（href 不带 autoload 标记）：
                // 刷新后服务端直接从这一页渲染并照常写进度，进度不丢。
                try { history.replaceState(null, '', href); } catch (e) {}
                if (result.title) document.title = result.title;

                var indicator = document.querySelector('.page-indicator');
                if (indicator && result.indicator) indicator.textContent = result.indicator;

                postProcess(result.nodes);
                // 分隔装饰插在新段第一行之前（夹在上一章末尾与新章开头之间）
                var lastSeg = segments[segments.length - 1];
                var anchor = lastSeg && lastSeg.lines && lastSeg.lines[0];
                function insertBeforeAnchor(el) {
                    if (anchor && anchor.parentNode === content) content.insertBefore(el, anchor);
                    else content.appendChild(el);   // 兜底
                }
                // 跨章分隔装饰：让章节切换有明显的视觉断点
                if (isChapterJump) {
                    var divider = document.createElement('div');
                    divider.className = 'autoload-chapter-divider';
                    divider.innerHTML = '<span class="acd-line"></span>' +
                        '<span class="acd-mark" aria-hidden="true">❖</span>' +
                        '<span class="acd-line"></span>';
                    insertBeforeAnchor(divider);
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
        var firstLines = content
            ? Array.prototype.slice.call(content.querySelectorAll('.content-line'))
            : [];
        segments.push({
            count: firstLines.length,
            page: firstPage,
            chapterIndex: ci,
            totalChapters: tc,
            totalPages: parseInt(app.totalPages, 10) || 0,
            lines: firstLines
        });
        pruneLineRefs();
        reportCurrentPage.lastSig = null;
        nextTarget = readInitialTarget();
        exhausted = !nextTarget;
        window.addEventListener('scroll', onScroll, { passive: true });
        initForeignObserver();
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
