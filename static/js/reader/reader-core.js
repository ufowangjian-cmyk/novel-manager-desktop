// ============================================
// reader-core.js - 阅读器内容处理核心
// 依赖：common.js
// 使用场景：novel_detail.html, read_chapter.html
// ============================================

(function () {
    'use strict';

    // ==================== 全局变量 ====================
    let currentNovelImagePath = null;
    let emojiMap = {};
    let imageMap = {};

    // ===== 转义 HTML =====
    function escapeHtml(text) {
        if (!text) return '';
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    // ==================== 表情映射 ====================
    async function loadEmojiMapping() {
        try {
            const [emojiRes, imageRes] = await Promise.all([
                fetch('/api/emoji/mapping'),
                fetch('/api/emoji/image-mapping')
            ]);
            emojiMap = await emojiRes.json();
            imageMap = await imageRes.json();
        } catch (err) {
            console.error('加载表情映射失败:', err);
            emojiMap = {};
            imageMap = {};
        }
    }

    // ==================== 表情转换 ====================
    function convertBracketEmoji(text, bracketLeft, bracketRight) {
        const escapedLeft = bracketLeft.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const escapedRight = bracketRight.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const pattern = new RegExp(`${escapedLeft}([\\s\\S]*?)${escapedRight}`, 'g');

        return text.replace(pattern, (match, content) => {
            const tempDiv = document.createElement('div');
            tempDiv.innerHTML = content;
            const plainName = tempDiv.textContent.trim();
            if (!plainName) return match;

            let name = plainName.replace(/(的)?表情$/, '').trim();
            if (!name || /^https?:\/\//i.test(name)) return match;

            if (imageMap[name]) {
                return `<img src="${imageMap[name]}" class="custom-emoji" alt="${name}">`;
            }
            if (emojiMap[name]) {
                return emojiMap[name];
            }
            return match;
        });
    }

    function convertTextEmoji(text) {
        if (!text) return text;
        let result = text;
        result = convertBracketEmoji(result, '（', '）');
        result = convertBracketEmoji(result, '(', ')');
        result = convertBracketEmoji(result, '【', '】');
        result = convertBracketEmoji(result, '[', ']');
        result = result.replace(/\[表情[：:]\s*([^\]]+)\]/g, (match, content) => {
            let name = content.replace(/(的)?表情$/, '').trim();
            if (imageMap[name]) return `<img src="${imageMap[name]}" class="custom-emoji" alt="${name}">`;
            if (emojiMap[name]) return emojiMap[name];
            return match;
        });
        return result;
    }

    // 提取单个表情转换逻辑为独立函数
    

    // ==================== 本地媒体标记识别 ====================
    // 统一识别 [img:xxx] / [图:xxx] / [image:xxx]
    //          [video:xxx] / [vid:xxx] / [视频:xxx]
    //          [audio:xxx] / [aud:xxx] / [音乐:xxx] / [音频:xxx]
    const LOCAL_MEDIA_MARK_PATTERN = /^(img|图|image|video|vid|视频|audio|aud|音乐|音频)[：:]/i;

    function isLocalMediaMark(text) {
        return LOCAL_MEDIA_MARK_PATTERN.test(text);
    }

    // ==================== 高亮功能 ====================
    function highlightQuotesAndBrackets(text) {
        if (!text) return text;

        // 先把完整 HTML 标签整体抽出来占位，处理完再按序放回。
        // 不这么做的话，标签**属性值**也会被下面的替换命中：
        // [img:xx caption=苏琴 cos 凝光自拍（原版）] 生成的 alt="…（原版）" 里，
        // 全角括号被换成 <span class="highlight-bracket">（原版）</span>，
        // 双引号提前闭合 → 页面上多出一行 `(原版) " loading="lazy" style="…">`。
        const _hlTags = [];
        let result = text.replace(/<[a-zA-Z\/!][^>]*>/g, function (tag) {
            _hlTags.push(tag);
            return '\u0001' + (_hlTags.length - 1) + '\u0002';
        });

        // 双引号（中文）- 允许内容包含HTML标签
        if (result.includes('\u201C') || result.includes('\u201D')) {
            result = result.replace(/\u201C((?:[^\u201D<]|<[^>]+>)+)\u201D/g,
                '<span class="highlight-quote-double">\u201C$1\u201D</span>');
        }

        // 日式括号 - 允许内容包含HTML标签
        if (result.includes('\u300C') || result.includes('\u300D')) {
            result = result.replace(/\u300C((?:[^\u300D<]|<[^>]+>)+)\u300D/g,
                '<span class="highlight-quote-double">\u300C$1\u300D</span>');
        }

        // 单引号（中文）- 允许内容包含HTML标签
        if (result.includes('\u2018') || result.includes('\u2019')) {
            result = result.replace(/[\u2018\u2019]((?:[^\u2019<]|<[^>]+>)+)[\u2018\u2019]/g,
                '<span class="highlight-quote-single">\u2018$1\u2019</span>');
        }

        // 英文单引号 - 允许内容包含HTML标签
        if (result.includes("'")) {
            result = result.replace(/'((?:[^'<]|<[^>]+>)+)'/g,
                '<span class="highlight-quote-single">\'$1\'</span>');
        }

        // 日式双括号 - 允许内容包含HTML标签
        if (result.includes('\u300E') || result.includes('\u300F')) {
            result = result.replace(/\u300E((?:[^\u300F<]|<[^>]+>)+)\u300F/g,
                '<span class="highlight-quote-single">\u300E$1\u300F</span>');
        }

        // 中文括号（）- 跨行支持，保护 <br> 标签
        if (result.includes('\uFF08') || result.includes('\uFF09')) {
            result = result.replace(/\uFF08((?:[^\uFF08\uFF09]|<br>|<[^>]+>)+)\uFF09/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                // 保留 <br> 标签，不转义
                return '<span class="highlight-bracket">\uFF08' + p1 + '\uFF09</span>';
            });
        }

        // 英文括号 - 跨行支持，保护 <br> 标签
        if (result.includes('(') || result.includes(')')) {
            result = result.replace(/\(((?:[^()]|<br>|<[^>]+>)+)\)/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-bracket">(' + p1 + ')</span>';
            });
        }

        // 方括号【】- 跨行支持，保护 <br> 标签
        if (result.includes('\u3010') || result.includes('\u3011')) {
            result = result.replace(/\u3010((?:[^\u3011]|<br>|<[^>]+>)+)\u3011/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-square-bracket">\u3010' + p1 + '\u3011</span>';
            });
        }
        
        // 全角方括号［］- 跨行支持，保护 <br> 标签（U+FF3B / U+FF3D）
        if (result.includes('［') || result.includes('］')) {
            result = result.replace(/［((?:[^］]|<br>|<[^>]+>)+)］/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-square-bracket-1">［' + p1 + '］</span>';
            });
        }

        // 半角方括号 [] - 跨行支持，跳过图片/视频/音频标记，保护 <br> 标签
        if (result.includes('[') || result.includes(']')) {
            result = result.replace(/\[((?:[^\[\]]|<br>|<[^>]+>)+)\]/gi, (match, p1) => {
                if (isLocalMediaMark(p1)) return match;
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-square-bracket-1">[' + p1 + ']</span>';
            });
        }

        // 中空方括号〖〗- 跨行支持，保护 <br> 标签
        if (result.includes('\u3016') || result.includes('\u3017')) {
            result = result.replace(/\u3016((?:[^\u3017]|<br>|<[^>]+>)+)\u3017/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-hollow-bracket">\u3016' + p1 + '\u3017</span>';
            });
        }

        // 龟甲括号〔〕- 跨行支持，保护 <br> 标签（U+3014 / U+3015）；与［］同档，复用其样式
        if (result.includes('\u3014') || result.includes('\u3015')) {
            result = result.replace(/\u3014((?:[^\u3015]|<br>|<[^>]+>)+)\u3015/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-square-bracket-1">\u3014' + p1 + '\u3015</span>';
            });
        }

        // 全角花括号｛｝- 跨行支持，保护 <br> 标签（U+FF5B / U+FF5D）；与（）同档，复用其样式
        if (result.includes('\uFF5B') || result.includes('\uFF5D')) {
            result = result.replace(/\uFF5B((?:[^\uFF5D]|<br>|<[^>]+>)+)\uFF5D/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-bracket">\uFF5B' + p1 + '\uFF5D</span>';
            });
        }

        // 书名号《》- 跨行支持，保护 <br> 标签
        if (result.includes('\u300A') || result.includes('\u300B')) {
            result = result.replace(/\u300A((?:[^\u300B]|<br>|<[^>]+>)+)\u300B/gi, (match, p1) => {
                if (p1.includes('http') || p1.includes('<a ')) return match;
                return '<span class="highlight-book">\u300A' + p1 + '\u300B</span>';
            });
        }

        // 还原被抽走的 HTML 标签
        if (_hlTags.length) {
            result = result.replace(/\u0001(\d+)\u0002/g, function (m, i) {
                return _hlTags[parseInt(i, 10)];
            });
        }

        return result;
    }

    // ==================== 图片链接转换 ====================

    // 常见的图片扩展名
    const IMAGE_EXTENSIONS = /\.(jpg|jpeg|png|gif|bmp|webp|svg)(\?.*)?$/i;

    // 判断是否是图片链接
    function isImageUrl(url) {
        if (IMAGE_EXTENSIONS.test(url)) return true;
        if (/[./](image|img|photo|pic|picture)[./]/i.test(url)) return true;
        return false;
    }

    // 创建带 fallback 的图片
    function createImageWithFallback(url) {
        const imgId = 'img_' + Math.random().toString(36).substr(2, 9);
        const safeUrl = url.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

        // 🔥 和老版本一样，紧凑一行，无换行无缩进
        // 2026-12-28 失败占位简化为空 div（样式由 CSS 负责，与载入骨架同款）；
        // 「查看原图」按钮和 data-fallback-url 是 viewer.min.js 之前的残留，已移除
        return '<span class="image-wrapper" id="' + imgId + '-wrapper"><img src="' + safeUrl + '" class="inline-image" referrerpolicy="no-referrer" loading="lazy" data-img-id="' + imgId + '" alt=""><div class="image-fallback-placeholder" id="' + imgId + '-placeholder" role="img" aria-label="图片加载失败" style="display:none;"></div></span>';
    }

    // URL 格式化函数
    function formatUrlForDisplay(url) {
        try {
            // 🔥 修复：先把 &amp; 替换为 &
            const decodedUrl = url.replace(/&amp;/g, '&');
            
            const parsed = new URL(decodedUrl);
            let domain = parsed.hostname.replace(/^www\./, '');
            let mainDomain = domain.replace(/\.(com|org|net|cn|io|tv|me|cc|xyz|top|club|vip|gov|edu|mil|info|biz)$/i, '');
            if (mainDomain.includes('.')) {
                mainDomain = mainDomain.split('.').pop();
            }
            
            // 🔥 从解码后的 URL 中提取 tid
            const tidMatch = decodedUrl.match(/[?&]tid=(\d+)/i);
            if (tidMatch) {
                return `${mainDomain}/${tidMatch[1]}`;
            }
            
            const path = parsed.pathname;
            
            // 🔥 1. 优先匹配 thread-数字(-数字) 格式 (sis001风格)
            let numMatch = path.match(/thread-(\d+(?:-\d+)*)/i);
            if (numMatch) {
                return `${mainDomain}/${numMatch[1]}`;
            }
            
            // 🔥 2. 匹配常见的帖子ID格式：路径最后的数字（至少5位，避免匹配年份/日期）
            //    比如 /htm_data/1412/20/1281755.html 提取 1281755
            numMatch = path.match(/\/(\d{5,})(?:\.html|\/|$)/);
            if (numMatch) {
                return `${mainDomain}/${numMatch[1]}`;
            }
            
            // 🔥 3. 匹配 /数字/数字 格式（提取最后一个数字）
            numMatch = path.match(/\/(\d+)\/(\d+)(?:\.html|\/|$)/);
            if (numMatch) {
                // 如果最后一个数字 >= 10000，认为是帖子ID
                if (parseInt(numMatch[2]) >= 10000) {
                    return `${mainDomain}/${numMatch[2]}`;
                }
                // 否则返回 第一个数字/第二个数字
                return `${mainDomain}/${numMatch[1]}/${numMatch[2]}`;
            }
            
            // 🔥 4. 最后尝试匹配普通的 /数字 格式
            numMatch = path.match(/\/(\d+)(?:\/|$)/);
            if (numMatch) {
                return `${mainDomain}/${numMatch[1]}`;
            }
            
            return mainDomain;
        } catch (e) {
            return url.length > 40 ? url.substring(0, 37) + '…' : url;
        }
    }

    // 转换图片链接
    function convertImageLinks(text) {
        if (!text || !text.includes('http')) return text;
        const urlPattern = /https?:\/\/[a-zA-Z0-9][-a-zA-Z0-9._~:/?#[\]@!$&'()*+,;=%]+/g;

        return text.replace(urlPattern, (match) => {
            let url = match;

            const openBrackets = (url.match(/[\[(【（]/g) || []).length;
            const closeBrackets = (url.match(/[\])】）]/g) || []).length;
            while (closeBrackets > openBrackets) {
                const lastChar = url.charAt(url.length - 1);
                if (/[)\]】）]/.test(lastChar)) {
                    url = url.slice(0, -1);
                } else {
                    break;
                }
            }

            const allowedEndChars = /[a-zA-Z0-9\/?=&%#_\-~]$/;
            while (url.length > 0 && !allowedEndChars.test(url.charAt(url.length - 1))) {
                const lastChar = url.charAt(url.length - 1);
                if (/[,.，。、；;:：!！?？'"]/.test(lastChar)) {
                    url = url.slice(0, -1);
                } else {
                    break;
                }
            }

            if (url.length < 10) return match;

            try {
                new URL(url);
            } catch (e) {
                url = url.replace(/[^a-zA-Z0-9\/?=&%#_\-~]+$/, '');
            }

            if (isImageUrl(url)) {
                return createImageWithFallback(url);
            }

            const displayText = formatUrlForDisplay(url);

            return `<a href="${url}" target="_blank" rel="noopener noreferrer" data-converted="true" class="pretty-link" title="${url}">${displayText}</a>`;
        });
    }

    // ==================== 配图功能 ====================

    // 异步初始化本地配图
    async function initLocalImagesAsync(filePath) {
        return new Promise(async (resolve) => {

            // filePath 由后端 url_for 编码一次（中文会变成 %XX）。
            // 老链接/老缓存里可能是编码过两次的 %25XX，所以这里解一次；
            // 文件名本身带 % 时 decodeURIComponent 会抛 URIError，兜底用原值。
            let decodedPath = filePath;
            try {
                decodedPath = decodeURIComponent(filePath);
            } catch (err) {
                console.warn('配图路径解码失败，按原值处理:', filePath);
            }
            const normalizedPath = decodedPath.replace(/\\/g, '/');
            let fileName, dirPath;

            if (normalizedPath.startsWith('/novels/')) {
                dirPath = '/novels';
                fileName = normalizedPath.replace('/novels/', '').replace(/\.(txt|TXT)$/, '');
            } else {
                let novelDir = '';
                try {
                    const configRes = await fetch('/config/get');
                    const config = await configRes.json();
                    novelDir = config.novel_dir || '';
                } catch (err) { }

                let fullPath = normalizedPath;
                // 相对路径（无盘符、不以斜杠开头）一律拼到书库根目录下。
                // 纯文件名是常态；书放进子目录时 file_path 会变成 a/b.txt，
                // 这里若只给纯文件名补前缀，dirPath 就成了相对路径，
                // 后端 os.path.realpath 会解析到进程工作目录，配图永远找不到。
                const isAbsolutePath = /^[A-Za-z]:[\\/]/.test(fullPath) || fullPath.startsWith('/');
                if (novelDir && !isAbsolutePath) {
                    let cleanNovelDir = novelDir.replace(/\\/g, '/');
                    if (cleanNovelDir.endsWith('/')) cleanNovelDir = cleanNovelDir.slice(0, -1);
                    fullPath = `${cleanNovelDir}/${normalizedPath}`;
                }
                fileName = fullPath.split('/').pop().replace(/\.(txt|TXT)$/, '');
                dirPath = fullPath.substring(0, fullPath.lastIndexOf('/'));
            }

            const possibleFolders = [
                `${dirPath}/${fileName}_images`,
                `${dirPath}/${fileName}_配图`,
                `${dirPath}/${fileName}`,
            ];

            try {
                const response = await fetch('/api/check_image_folder', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ folders: possibleFolders })
                });

                const data = await response.json();

                if (data.exists) {
                    currentNovelImagePath = data.path;
                }
            } catch (err) {
                console.error('❌ 检查配图文件夹失败:', err);
            }

            resolve();
        });
    }

    // 解析图片参数
    function parseImageParams(params) {
        const result = {
            width: null,
            align: 'center',
            caption: null
        };

        if (!params) return result;

        let captionMatch = params.match(/caption=([^=]+?)(?=\s+(?:w|width|align)=|$)/i);
        if (captionMatch && captionMatch[1]) {
            let captionValue = captionMatch[1].trim();
            captionValue = captionValue.replace(/\s+$/, '');
            result.caption = captionValue;
            params = params.replace(/caption=[^=]+?(?=\s+(?:w|width|align)=|$)/i, '');
        }

        const paramPattern = /(\w+)=([^\s\]]+)/g;
        let match;
        while ((match = paramPattern.exec(params)) !== null) {
            const key = match[1].toLowerCase();
            const value = match[2];
            if (key === 'w' || key === 'width') {
                result.width = value;
            } else if (key === 'align') {
                result.align = value;
            }
        }

        return result;
    }

    // 创建本地图片元素
    function createLocalImageElement(folderPath, imageName, params, originalText) {
        const imgId = 'local_' + Math.random().toString(36).substr(2, 9);
        const imageUrl = `/api/local_image?folder=${encodeURIComponent(folderPath)}&name=${encodeURIComponent(imageName)}`;
        const widthStyle = params.width ? `max-width: ${params.width}px;` : '';

        let alignStyle = 'margin-left: auto; margin-right: auto;';
        let imgAlignStyle = 'display: block; margin: 0 auto;';
        if (params.align === 'left') {
            alignStyle = 'margin-left: 0; margin-right: auto;';
            imgAlignStyle = 'display: block;';
        } else if (params.align === 'right') {
            alignStyle = 'margin-left: auto; margin-right: 0;';
            imgAlignStyle = 'display: block;';
        }

        // 🔥 修复：trim() 去掉首尾空格
        let customCaption = params.caption || '';
        let caption = customCaption ? customCaption.trim() : '';
        const altText = caption || imageName;

        const figure = document.createElement('figure');
        figure.className = 'local-image-figure';
        figure.style.cssText = alignStyle;

        const img = document.createElement('img');
        img.src = imageUrl;
        img.className = 'local-image loaded';
        img.alt = altText;
        img.loading = 'lazy';
        img.style.cssText = widthStyle + imgAlignStyle + 'max-width:100%;height:auto;';

        img.onerror = function () {
            this.style.display = 'none';
            const placeholder = document.createElement('div');
            placeholder.className = 'local-image-error';
            placeholder.innerHTML = `
                <span class="error-icon">🖼️</span>
                <p>图片 "${escapeHtml(imageName)}" 未找到</p>
                <p class="error-hint">请将图片放入配图文件夹</p>
                <button class="open-image-folder-btn" onclick="window.openImageFolder('${folderPath.replace(/'/g, "\\'")}')">
                    📁 打开配图文件夹
                </button>
            `;
            this.parentNode.appendChild(placeholder);
        };

        figure.appendChild(img);

        if (caption) {
            const figcaption = document.createElement('figcaption');
            figcaption.className = 'local-image-caption';
            figcaption.textContent = caption;
            // 🔥 内联样式强制取消缩进
            figcaption.style.textIndent = '0';
            figcaption.style.textAlign = 'center';
            figure.appendChild(figcaption);
        }

        return figure.outerHTML;
    }

    // 转换本地图片标记
    // 没找到配图目录时标记原样保留 —— 后面的 convertTextEmoji 还要靠它把
    // [img:封面] 解析成图片表情，提前改成「📷 [封面]」会把表情也一起吃掉。
    function convertLocalImages(text) {
        if (!text) return text;
        const localImagePattern = /\[(img|图|image)[：:]\s*([^\s\]]+)(?:\s+([^\]]*))?\]/gi;

        return text.replace(localImagePattern, (match, type, imageName, params) => {
            if (!currentNovelImagePath) {
                return match;
            }
            const styleParams = parseImageParams(params);
            return createLocalImageElement(currentNovelImagePath, imageName, styleParams, match);
        });
    }

    // 查找相似的文件名
    

    // 打开配图文件夹
    function openImageFolder(folderPath) {
        fetch('/api/open_folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path: folderPath })
        });
    }

    // ==================== 本地视频转换功能 ====================

    // 解析视频参数
    function parseVideoParams(params) {
        const result = {
            width: null,
            align: 'center',
            caption: null,
            autoplay: false,
            loop: false,
            muted: false
        };

        if (!params) return result;

        const captionPattern = /caption=([^\]]+)/i;
        const captionMatch = params.match(captionPattern);
        if (captionMatch && captionMatch[1]) {
            result.caption = captionMatch[1].trim();
            params = params.replace(captionPattern, '');
        }

        const paramPattern = /(\w+)=([^\s\]]+)/g;
        let match;
        while ((match = paramPattern.exec(params)) !== null) {
            const key = match[1].toLowerCase();
            const value = match[2];

            if (key === 'w' || key === 'width') {
                result.width = value;
            } else if (key === 'align') {
                result.align = value;
            } else if (key === 'autoplay') {
                result.autoplay = value === 'true' || value === '1';
            } else if (key === 'loop') {
                result.loop = value === 'true' || value === '1';
            } else if (key === 'muted') {
                result.muted = value === 'true' || value === '1';
            }
        }

        return result;
    }

    // <source type> 只是「让浏览器判断要不要试」的提示，写错会被直接跳过：
    // Edge/Chromium 里 canPlayType('video/quicktime') 返回空串，把 .mov 标成
    // 它真正的 MIME 反而整段不加载（2026-12-28 无头 Edge 实测）。MOV 与 MP4
    // 同为 ISO BMFF，统一按 video/mp4 交给同一套解复用器；能不能出画面取决于
    // 编码：H.264/VP9 有软解就行；H.265(HEVC) 只能走显卡硬解（Chromium 不做
    // 软件解码）。装了 HEVC 扩展、显卡也支持硬解时照常播放；缺硬解就是下面
    // 那条「只有声音、没有画面」。
    function videoMimeHint(videoName) {
        const match = /\.([a-z0-9]+)$/i.exec(videoName || '');
        if (!match) return 'video/mp4';
        const ext = match[1].toLowerCase();
        if (ext === 'webm') return 'video/webm';
        if (['mp4', 'm4v', 'mov', 'mkv', 'avi', 'flv', 'wmv'].indexOf(ext) !== -1) return 'video/mp4';
        return '';
    }

    // 音频的 <source type>：Chromium 对音频比视频宽容（取回后仍按内容嗅探），
    // 但标错会让解码器按错的容器去解——.ogg 标成 audio/mpeg 会解出 0.36s 的
    // 假时长（2026-12-28 实测：不写 type 是 2.00s）。所以按扩展名给真实 MIME；
    // 认不出就不写 type，交给浏览器自己嗅探。
    function audioMimeHint(audioName) {
        const match = /\.([a-z0-9]+)$/i.exec(audioName || '');
        if (!match) return '';
        const hints = {
            mp3: 'audio/mpeg',
            m4a: 'audio/mp4',
            m4b: 'audio/mp4',
            aac: 'audio/aac',
            wav: 'audio/wav',
            flac: 'audio/flac',
            ogg: 'audio/ogg',
            oga: 'audio/ogg',
            opus: 'audio/ogg',
            wma: 'audio/x-ms-wma'
        };
        return hints[match[1].toLowerCase()] || '';
    }

    // 放不出来时补一句可读提示：缺硬解的 HEVC（或 ProRes）在浏览器里多半是静默失败
    // （一直黑屏），光看 <video> 本身察觉不到原因。两个入口都要兜：
    //   1) error 不冒泡，用捕获阶段监听；且 Chromium 把错误报在 <source>
    //      上、<video> 自己不一定收到（2026-12-28 无头 Edge 实测）；
    //   2) 认不出的编码有时既不报错也不出画面，loadstart 后 10 秒还没元数据
    //      就按超时算。
    (function bindLocalVideoHint() {
        const HINT_TIMEOUT = 10000;

        function videoOf(el) {
            if (!el) return null;
            if (el.tagName === 'VIDEO') return el;
            if (el.tagName === 'SOURCE' && el.parentNode && el.parentNode.tagName === 'VIDEO') {
                return el.parentNode;
            }
            return null;
        }

        function showHint(video, text) {
            const figure = video && video.closest && video.closest('.local-video-figure');
            if (!figure || figure.querySelector('.local-video-error')) return;
            const tip = document.createElement('p');
            tip.className = 'local-video-error';
            tip.style.cssText = 'margin:6px 0 0;font-size:12px;line-height:1.6;color:#b45309;';
            tip.textContent = text;
            figure.appendChild(tip);
        }

        document.addEventListener('error', function (event) {
            const video = videoOf(event.target);
            if (!video || !video.closest('.local-video-figure')) return;
            showHint(video, '这段视频无法在此浏览器播放（多为 H.265/HEVC 或 ProRes 编码），转成 H.264 的 MP4 后即可正常观看。');
        }, true);

        document.addEventListener('loadstart', function (event) {
            const video = videoOf(event.target);
            if (!video || !video.closest('.local-video-figure')) return;
            setTimeout(function () {
                if (video.readyState === 0 && !video.error) {
                    showHint(video, '这段视频迟迟没有出画面，可能是 H.265/HEVC 或 ProRes 编码，浏览器解不了；转成 H.264 的 MP4 后可正常观看。');
                }
            }, HINT_TIMEOUT);
        }, true);

        document.addEventListener('loadedmetadata', function (event) {
            const video = videoOf(event.target);
            if (!video || !video.closest('.local-video-figure')) return;
            // 有元数据却拿不到画面尺寸 = 只有能解码的音轨，视频轨解不了。缺硬解
            // 的 HEVC 就是这个表现：不报错、进度条会走、画面永远黑（2026-12-28
            // 同一文件对照实测：无 GPU 时 readyState=4 / videoWidth=0，接上 4060 Ti
            // 硬解后 videoWidth 立刻是 1298×2860 并正常播放）。
            if (!video.videoWidth) {
                showHint(video, '这段视频只有声音、没有画面：当前环境没有可用的 H.265/HEVC 硬解码（或 ProRes），只解出了音轨。转成 H.264 的 MP4 即可正常观看。');
            }
        }, true);
    })();

    // 音频放不出来时补一句提示。WMA 这类没有解码器的格式连 error 都不报：
    // 取源阶段就把 networkState 停在 NETWORK_NO_SOURCE，控件显示 0:00、点播放
    // 毫无反应（2026-12-28 实测 rs=0 / net=3 / 无任何事件）。所以除了 error，
    // 还要在元素插入后过几秒复查一次状态。
    (function bindLocalAudioHint() {
        const CHECK_DELAY = 6000;
        const FAIL_TEXT = '这段音频无法在此浏览器播放（多为 WMA 等不支持的编码），转成 MP3 或 M4A 后即可正常收听。';

        function audioOf(el) {
            if (!el) return null;
            if (el.tagName === 'AUDIO') return el;
            if (el.tagName === 'SOURCE' && el.parentNode && el.parentNode.tagName === 'AUDIO') {
                return el.parentNode;
            }
            return null;
        }

        function figureOf(audio) {
            return audio && audio.closest ? audio.closest('.local-audio-figure') : null;
        }

        function showHint(audio) {
            const figure = figureOf(audio);
            if (!figure || figure.querySelector('.local-audio-error')) return;
            const tip = document.createElement('p');
            tip.className = 'local-audio-error';
            tip.style.cssText = 'margin:6px 0 0;font-size:12px;line-height:1.6;color:#b45309;';
            tip.textContent = FAIL_TEXT;
            figure.appendChild(tip);
        }

        function check(audio) {
            if (!audio || !audio.isConnected || !figureOf(audio)) return;
            // error：容器或编码被明确拒绝；NETWORK_NO_SOURCE：所有 <source> 都被否掉
            if (audio.error || audio.networkState === 3) showHint(audio);
        }

        document.addEventListener('error', function (event) {
            const audio = audioOf(event.target);
            if (audio) check(audio);
        }, true);

        // 首次渲染、每次翻页重建正文后，新插入的 <audio> 都要照顾到
        function sweep() {
            document.querySelectorAll('.local-audio-figure audio').forEach(function (audio) {
                if (audio.__nmHintArmed) return;
                audio.__nmHintArmed = true;
                if (audio.readyState > 0) return;
                setTimeout(function () { check(audio); }, CHECK_DELAY);
            });
        }

        let sweepTimer = 0;
        function scheduleSweep() {
            if (sweepTimer) return;
            sweepTimer = setTimeout(function () { sweepTimer = 0; sweep(); }, 300);
        }

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', scheduleSweep);
        } else {
            scheduleSweep();
        }
        if (window.MutationObserver && document.body) {
            new MutationObserver(scheduleSweep).observe(document.body, { childList: true, subtree: true });
        }
    })();


    // 创建本地视频元素
    function createLocalVideoElement(folderPath, videoName, params) {
        const videoId = 'local_video_' + Math.random().toString(36).substr(2, 9);
        const videoUrl = `/api/local_video?folder=${encodeURIComponent(folderPath)}&name=${encodeURIComponent(videoName)}`;

        const posterCandidates = [
            videoName,
            `${videoName}_poster`,
            `${videoName}_cover`,
            videoName.replace(/_\d+$/, ''),
            videoName.replace(/[0-9]+$/, ''),
        ];

        let posterUrl = '';
        if (posterCandidates.length > 0 && posterCandidates[0]) {
            posterUrl = `/api/local_image?folder=${encodeURIComponent(folderPath)}&name=${posterCandidates[0]}`;
        }

        const widthStyle = params.width ? `max-width: ${params.width}px;` : '';

        let alignStyle = 'margin-left: auto; margin-right: auto;';
        if (params.align === 'left') {
            alignStyle = 'margin-left: 0; margin-right: auto;';
        } else if (params.align === 'right') {
            alignStyle = 'margin-left: auto; margin-right: 0;';
        }

        const attrs = [
            'controls',
            'preload="metadata"',
            `style="width:100%;max-width:100%;border-radius:12px;box-shadow:0 4px 16px rgba(0,0,0,0.15);background:#000;display:block;"`
        ];

        if (posterUrl) {
            attrs.push(`poster="${posterUrl}"`);
        }

        if (params.autoplay) attrs.push('autoplay');
        if (params.loop) attrs.push('loop');
        if (params.muted) attrs.push('muted');

        let html = '<figure class="local-video-figure"';
        if (alignStyle || widthStyle) {
            html += ` style="${alignStyle} ${widthStyle}"`;
        }
        html += '>';
        html += `<video ${attrs.join(' ')}>`;
        const mimeHint = videoMimeHint(videoName);
        html += `<source src="${videoUrl}"${mimeHint ? ` type="${mimeHint}"` : ''}>`;
        html += '您的浏览器不支持视频播放';
        html += '</video>';

        if (params.caption) {
            html += `<figcaption class="local-video-caption">${params.caption}</figcaption>`;
        }

        html += '</figure>';
        return html;
    }

    // 转换本地视频标记
    function convertLocalVideos(text) {
        if (!text) return text;
        if (!currentNovelImagePath) {
            const videoPattern = /\[(video|vid|视频)[：:]\s*([^\s\]]+)(?:\s+([^\]]*))?\]/gi;
            return text.replace(videoPattern, (match, type, videoName) => {
                return `<span class="local-video-missing">🎬 [${videoName}]</span>`;
            });
        }

        const localVideoPattern = /\[(video|vid|视频)[：:]\s*([^\s\]]+)(?:\s+([^\]]*))?\]/gi;
        return text.replace(localVideoPattern, (match, type, videoName, params) => {
            const styleParams = parseVideoParams(params);
            return createLocalVideoElement(currentNovelImagePath, videoName, styleParams);
        });
    }

    // ==================== 本地音频转换功能 ====================

    // 解析音频参数
    function parseAudioParams(params) {
        const result = {
            caption: null,
            autoplay: false,
            loop: false,
            muted: false,
            volume: 1.0,
            width: null,
            align: 'center'
        };

        if (!params) return result;

        const captionPattern = /caption=([^\]]+)/i;
        const captionMatch = params.match(captionPattern);
        if (captionMatch && captionMatch[1]) {
            result.caption = captionMatch[1].trim();
            params = params.replace(captionPattern, '');
        }

        const paramPattern = /(\w+)=([^\s\]]+)/g;
        let match;
        while ((match = paramPattern.exec(params)) !== null) {
            const key = match[1].toLowerCase();
            const value = match[2];

            if (key === 'w' || key === 'width') {
                result.width = value;
            } else if (key === 'align') {
                result.align = value;
            } else if (key === 'autoplay') {
                result.autoplay = value === 'true' || value === '1';
            } else if (key === 'loop') {
                result.loop = value === 'true' || value === '1';
            } else if (key === 'volume') {
                result.volume = parseFloat(value);
                if (isNaN(result.volume)) result.volume = 1.0;
                result.volume = Math.max(0, Math.min(1, result.volume));
            }
        }

        return result;
    }

    // 创建本地音频元素
    function createLocalAudioElement(folderPath, audioName, params) {
        const audioId = 'local_audio_' + Math.random().toString(36).substr(2, 9);
        const audioUrl = `/api/local_audio?folder=${encodeURIComponent(folderPath)}&name=${encodeURIComponent(audioName)}`;

        const widthStyle = params.width ? `max-width: ${params.width}px;` : '';

        let alignStyle = 'margin-left: auto; margin-right: auto;';
        if (params.align === 'left') {
            alignStyle = 'margin-left: 0; margin-right: auto;';
        } else if (params.align === 'right') {
            alignStyle = 'margin-left: auto; margin-right: 0;';
        }

        const attrs = [
            'controls',
            'preload="metadata"',
            `style="width:100%;border-radius:8px;"`
        ];

        if (params.autoplay) attrs.push('autoplay');
        if (params.loop) attrs.push('loop');
        if (params.volume !== 1.0) attrs.push(`volume="${params.volume}"`);

        let html = '<figure class="local-audio-figure"';
        if (alignStyle || widthStyle) {
            html += ` style="${alignStyle} ${widthStyle}"`;
        }
        html += '>';
        html += `<audio ${attrs.join(' ')}>`;
        const audioHint = audioMimeHint(audioName);
        html += `<source src="${audioUrl}"${audioHint ? ` type="${audioHint}"` : ''}>`;
        html += '您的浏览器不支持音频播放';
        html += '</audio>';

        if (params.caption) {
            html += `<figcaption class="local-audio-caption">${params.caption}</figcaption>`;
        }

        html += '</figure>';
        return html;
    }

    // 转换本地音频标记
    function convertLocalAudios(text) {
        if (!text) return text;
        if (!currentNovelImagePath) {
            const audioPattern = /\[(audio|aud|音乐|音频)[：:]\s*([^\s\]]+)(?:\s+([^\]]*))?\]/gi;
            return text.replace(audioPattern, (match, type, audioName) => {
                return `<span class="local-audio-missing">🎵 [${audioName}]</span>`;
            });
        }

        const localAudioPattern = /\[(audio|aud|音乐|音频)[：:]\s*([^\s\]]+)(?:\s+([^\]]*))?\]/gi;
        return text.replace(localAudioPattern, (match, type, audioName, params) => {
            const styleParams = parseAudioParams(params);
            return createLocalAudioElement(currentNovelImagePath, audioName, styleParams);
        });
    }

    // ==================== 完结标记转换（完整版）====================

    // 完结标记配置
    const ENDING_MARKS = {
        chinese: [
            '全文完', '全书完', '全剧终', '本文完', '本书完', '本篇完', '完结', '完本', '完',
        ],
        brackets: [
            '全文完', '全书完', '全剧终', '完结', '本书完', '正文完', '本篇完', '完本', '完',
            'THE END', 'END',
        ],
        english: ['THE END', 'END']
    };

    // 自动生成带各种括号的完结标记
    function generateBracketedEndings() {
        const brackets = [
            ['（', '）'], ['[', ']'], ['【', '】'],
            ['《', '》'], ['——', '——'], ['－', '－'],
        ];
        const endings = [];
        for (const mark of ENDING_MARKS.brackets) {
            endings.push(mark);
            for (const [left, right] of brackets) {
                endings.push(`${left}${mark}${right}`);
            }
        }
        return endings;
    }

    // 获取完整的完结标记列表
    function getEndingMarkList() {
        const marks = [
            ...ENDING_MARKS.chinese,
            ...generateBracketedEndings(),
            ...ENDING_MARKS.english
        ];
        return [...new Map(marks.map(m => [m.toLowerCase(), m])).values()];
    }

    // 构建正则表达式
    function buildEndingPattern() {
        const marks = getEndingMarkList();
        const escapeRegex = (str) => str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const escapedMarks = marks.map(escapeRegex);
        escapedMarks.sort((a, b) => b.length - a.length);
        const pattern = `^(\\s*(${escapedMarks.join('|')})\\s*)$`;
        return new RegExp(pattern, 'i');
    }

    // 完结标记转换函数
    function convertEndingMark(text) {
        if (!text) return text;

        // 提取纯文本用于匹配（去除 HTML 标签）
        const tempDiv = document.createElement('div');
        tempDiv.innerHTML = text;
        const trimmed = tempDiv.textContent.trim();

        const pattern = buildEndingPattern();
        if (pattern.test(trimmed)) {
            return `<div class="ending-wrapper"><img src="/static/images/end.svg" alt="全文完" class="ending-image"></div>`;
        }
        return text;
    }

    // ==================== 图片、表情、链接转换、高亮（完整版）====================
    // ==================== 图片、表情、链接转换、高亮（in-place 增量版）====================
    // 与 Docker 版 reader-core.js 同一份实现（2026-12-23 对齐）：
    //   1. 只转换没有 data-converted 标记的 .content-line，转换完打标记 → 天然增量；
    //      旧行永不重碰 → 视频/音频行、播放状态不会被洗掉；
    //   2. 不重建容器 → 章节分隔装饰、提示行、empty-line 全部天然保留；
    //   3. 转换链只此一份：首屏内联、无缝续读都调这个函数，不再各自复制一条链。
    // 标记时机：本函数标记「转换过的行」；styleChapterTitles 之后的标题/分隔行同样带着
    // 本函数打的标记（转换先于美化），不会被二次转换。
    // 旧的全量重建版 processTextNodesOnly 已于同日删除：它只覆盖部分括号、且会二次包裹 span，
    // 全仓没有任何调用点，留着只会被误用。
    function convertAllTextEmoji() {
        const readingContent = document.getElementById('readingContent');
        if (!readingContent) return;

        const lines = readingContent.querySelectorAll('.content-line:not([data-converted])');
        if (lines.length === 0) return;

        lines.forEach(line => {
            // 分隔符行（已被 styleChapterTitles 处理过）：无可转换文本，只补标记
            if (line.hasAttribute('data-type')) {
                line.dataset.converted = '1';
                return;
            }

            let text = line.innerHTML;
            const originalText = text;

            // 转换链：本地媒体 → 链接 → 表情 → 高亮 → 完结标记（与首屏内联完全同序）
            if (typeof convertLocalImages === 'function') text = convertLocalImages(text);
            if (typeof convertLocalVideos === 'function') text = convertLocalVideos(text);
            if (typeof convertLocalAudios === 'function') text = convertLocalAudios(text);
            if (typeof convertImageLinks === 'function') text = convertImageLinks(text);
            if (typeof convertTextEmoji === 'function') text = convertTextEmoji(text);
            if (typeof highlightQuotesAndBrackets === 'function') text = highlightQuotesAndBrackets(text);
            if (typeof convertEndingMark === 'function') text = convertEndingMark(text);

            if (text !== originalText) line.innerHTML = text;
            line.dataset.converted = '1';
        });
    }
    // ==================== 连续配图 → 画廊 ====================
    // 阅读页把正文逐行渲染成 .content-line（空行是 .empty-line），
    // [img:xxx] 转换后每行是 <figure class="local-image-figure">…</figure>。
    // 连续 N 张这样的大图要占掉十几屏滚动，合并成缩略图网格省距离
    //（N 由配置页 gallery_min_images 控制，默认 3，0 = 关闭）。
    //
    // 约束（重要）：
    //  1. 只搬动已有 DOM 节点，不重建 <img> —— Viewer.js 收集到的图片顺序、
    //     loading="lazy"、onerror 兜底、alt（灯箱标题）全部原样保留；
    //  2. 必须在 initViewerJS() 之前调用，Viewer 按 DOM 顺序串灯箱；
    //  3. 只认「整行只有一张本地配图」的行，图文混排 / 外链图不参与；
    //  4. 分页边界：只处理当前页内的连续段，不跨页合并。
    const GALLERY_MIN_IMAGES = 3;

    // 判断这一行是不是「整行只有一个媒体」，返回 'image' / 'video' / null。
    // 音频不参与：方形网格裁不出波形，而且音频条本身就很矮，塞进去更难看。
    function galleryMediaKind(node) {
        if (!node || !node.classList || !node.classList.contains('content-line')) return null;

        let figure = null;
        let kind = null;
        for (const child of node.children) {
            if (!child.classList) continue;
            const isImg = child.classList.contains('local-image-figure');
            const isVid = child.classList.contains('local-video-figure');
            if (!isImg && !isVid) continue;
            if (figure) return null;               // 一行两个媒体，不动
            figure = child;
            kind = isVid ? 'video' : 'image';
        }
        if (!figure) return null;
        if (kind === 'image' && !figure.querySelector('img.local-image')) return null;
        if (kind === 'video' && !figure.querySelector('video')) return null;

        // 行内除了图注/视频说明不该有别的文字，避免把「正文 + 配图」吞进画廊
        const caption = figure.querySelector('.local-image-caption, .local-video-caption');
        const rest = (node.textContent || '').replace(caption ? caption.textContent : '', '').trim();
        if (rest !== '') return null;
        return kind;
    }

    function groupConsecutiveImages(container, minImages) {
        // minImages 来自配置页 gallery_min_images（window.readerCfgGalleryMin）。
        // 0 / 1 = 关闭画廊；没传或非法时回退到内置默认 3。
        const parsed = parseInt(minImages, 10);
        const threshold = Number.isFinite(parsed) ? parsed : GALLERY_MIN_IMAGES;
        if (!container || threshold < 2) return 0;

        const groups = [];
        let images = [];
        let tailGaps = [];   // 尚未确认的空行：夹在图片之间才算段内空行
        let innerGaps = [];  // 已确认夹在两张图之间的空行

        function flush() {
            if (images.length >= threshold) {
                groups.push({ images: images.slice(), gaps: innerGaps.slice() });
            }
            images = [];
            tailGaps = [];
            innerGaps = [];
        }

        Array.from(container.children).forEach(node => {
            if (galleryMediaKind(node)) {
                innerGaps.push(...tailGaps);       // 这些空行确认在段内
                tailGaps = [];
                images.push(node);
            } else if (images.length) {
                if (node.classList && node.classList.contains('empty-line')) {
                    tailGaps.push(node);           // 段尾空行先挂着，不删
                } else {
                    flush();                       // 遇到正文/标题，本组结束
                }
            }
        });
        flush();

        groups.forEach(group => {
            const total = group.images.length;
            const videoCount = group.images.filter(line => galleryMediaKind(line) === 'video').length;
            const imageCount = total - videoCount;
            const gallery = document.createElement('div');
            gallery.className = 'image-gallery';
            gallery.setAttribute('data-count', String(total));

            // 顶部：数量 + 「竖向展开」开关（只影响这一组，不落设置、不持久化）
            const bar = document.createElement('div');
            bar.className = 'image-gallery-bar';
            const label = document.createElement('span');
            label.className = 'image-gallery-label';
            label.textContent = videoCount
                ? `🎬 ${imageCount ? imageCount + ' 张配图 + ' : ''}${videoCount} 个视频`
                : `🖼️ 连续 ${total} 张配图`;
            const toggle = document.createElement('button');
            toggle.type = 'button';
            toggle.className = 'image-gallery-toggle';
            toggle.textContent = '竖向展开';
            toggle.setAttribute('aria-pressed', 'false');
            bar.appendChild(label);
            bar.appendChild(toggle);
            gallery.appendChild(bar);

            const grid = document.createElement('div');
            grid.className = 'image-gallery-grid';

            // 记住 w= / align= 生成的内联样式，切回竖向时还原。
            // 视频额外收掉控件：方块格子里塞播放器太挤，点一下展开成正常尺寸再播。
            group.images.forEach(line => {
                const kind = galleryMediaKind(line);
                const figure = line.querySelector('.local-image-figure, .local-video-figure');
                const inner = kind === 'video'
                    ? figure.querySelector('video')
                    : figure.querySelector('img.local-image');
                [figure, inner].forEach(el => {
                    if (!el) return;
                    const inline = el.getAttribute('style');
                    if (inline) {
                        el.dataset.galleryInlineStyle = inline;
                        el.removeAttribute('style');
                    }
                });
                if (kind === 'video' && inner) {
                    inner.dataset.galleryControls = '1';
                    inner.removeAttribute('controls');
                    inner.setAttribute('preload', 'none');
                }
                grid.appendChild(figure);          // 搬节点，不是重建
            });
            gallery.appendChild(grid);

            function applyStacked(stacked) {
                gallery.classList.toggle('is-stacked', stacked);
                toggle.textContent = stacked ? '收起为画廊' : '竖向展开';
                toggle.setAttribute('aria-pressed', stacked ? 'true' : 'false');
                grid.querySelectorAll('.local-image-figure, .local-video-figure').forEach(figure => {
                    const inner = figure.querySelector('img.local-image, video');
                    [figure, inner].forEach(el => {
                        if (!el) return;
                        if (stacked && el.dataset.galleryInlineStyle) {
                            el.setAttribute('style', el.dataset.galleryInlineStyle);
                        } else {
                            el.removeAttribute('style');
                        }
                    });
                    const video = figure.querySelector('video');
                    if (video && video.dataset.galleryControls) {
                        if (stacked) {
                            video.setAttribute('controls', '');
                            video.setAttribute('preload', 'metadata');
                        } else {
                            video.removeAttribute('controls');
                            video.setAttribute('preload', 'none');
                        }
                    }
                });
            }

            toggle.addEventListener('click', function () {
                applyStacked(!gallery.classList.contains('is-stacked'));
            });

            // 点视频格：先展开这一组，再滚进视线并播放（网格里没有控件可点）
            grid.addEventListener('click', function (e) {
                const figure = e.target.closest ? e.target.closest('.local-video-figure') : null;
                if (!figure || !grid.contains(figure)) return;
                e.preventDefault();
                e.stopPropagation();
                if (!gallery.classList.contains('is-stacked')) applyStacked(true);
                const video = figure.querySelector('video');
                if (!video) return;
                try { video.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
                const played = video.play();
                if (played && played.catch) played.catch(function () {});
            });

            group.images[0].replaceWith(gallery);
            group.images.slice(1).forEach(node => node.remove());
            group.gaps.forEach(node => node.remove());
        });

        return groups.length;
    }

    // ==================== 暴露 API ====================
    window.loadEmojiMapping = loadEmojiMapping;
    window.convertTextEmoji = convertTextEmoji;
    
    window.highlightQuotesAndBrackets = highlightQuotesAndBrackets;
    window.convertImageLinks = convertImageLinks;
    window.isImageUrl = isImageUrl;
    window.createImageWithFallback = createImageWithFallback;
    window.formatUrlForDisplay = formatUrlForDisplay;
    window.initLocalImagesAsync = initLocalImagesAsync;
    window.convertLocalImages = convertLocalImages;
    window.groupConsecutiveImages = groupConsecutiveImages;
    window.convertLocalVideos = convertLocalVideos;
    window.convertLocalAudios = convertLocalAudios;
    
    window.openImageFolder = openImageFolder;
    
    window.convertEndingMark = convertEndingMark;
    
    window.convertAllTextEmoji = convertAllTextEmoji;
    
    window.escapeHtml = escapeHtml;

})();