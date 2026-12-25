// ============================================
// common.js - 通用功能模块
// ============================================

// ============================================
// 内联图（.inline-image）加载完成 / 失败兜底
// ============================================
// 2026-12-25：此前 createImageWithFallback() 只生成了 .image-fallback-placeholder
// 的结构和样式，没有任何代码在 error 时把它显示出来 —— 外链图挂了只剩一个
// 100x50 的僵尸骨架，"查看原图"也点不到；同时阅读页的 .inline-image 从不加
// .loaded，骨架动效一直挂在图片后面。
// 这里用 document 捕获级委托统一处理（img 的 load/error 不冒泡，只有捕获阶段
// 能在 document 上收到）。阅读页 / 详情页 / 首页都引本文件，一份覆盖三处。
(function () {
    'use strict';

    var PLACEHOLDER_SVG = '/static/images/image-placeholder.svg';

    function isInlineImage(el) {
        return el && el.tagName === 'IMG' && el.classList &&
            el.classList.contains('inline-image');
    }

    // 找（必要时补）图片对应的失败占位块。结构复用 reader-core.js 生成的那套：
    // <div class="image-fallback-placeholder"><img class="fallback-image"><a class="fallback-link">
    function fallbackBox(img) {
        var wrap = img.parentNode;
        var box = wrap && wrap.querySelector ?
            wrap.querySelector('.image-fallback-placeholder') : null;
        if (box) { return box; }

        box = document.createElement('div');
        box.className = 'image-fallback-placeholder';

        var pic = document.createElement('img');
        pic.className = 'fallback-image';
        pic.src = PLACEHOLDER_SVG;
        pic.alt = '图片加载失败';
        box.appendChild(pic);

        var url = img.getAttribute('data-fallback-url') || img.currentSrc || img.src || '';
        if (url) {
            var link = document.createElement('a');
            link.className = 'fallback-link';
            link.href = url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.textContent = '查看原图';
            box.appendChild(link);
        }

        (wrap || document.body).appendChild(box);
        return box;
    }

    // kind: 'load' | 'error' | null（null = 按 img 当前状态判断）
    function settle(img, kind) {
        if (!isInlineImage(img)) { return; }
        var state = img.getAttribute('data-nm-img');
        if (state === 'ok' || state === 'fail') { return; }

        var failed = (kind === 'error') ||
            (kind === null && img.complete && img.naturalWidth === 0);

        if (failed) {
            img.setAttribute('data-nm-img', 'fail');
            img.classList.add('loaded');    // 停掉骨架动效、放开 min-width/min-height
            img.style.display = 'none';     // 让位给占位块
            var box = fallbackBox(img);
            if (box) { box.style.display = 'flex'; }
        } else if (kind === 'load' || (img.complete && img.naturalWidth > 0)) {
            img.setAttribute('data-nm-img', 'ok');
            img.classList.add('loaded');
        }
    }

    function onMediaEvent(e) {
        settle(e.target, e.type === 'error' ? 'error' : 'load');
    }

    document.addEventListener('load', onMediaEvent, true);
    document.addEventListener('error', onMediaEvent, true);

    // 兜住「脚本执行前就已经加载完/失败完」的图（详情页服务端直出、缓存命中）
    function sweep() {
        var imgs = document.querySelectorAll('img.inline-image');
        for (var i = 0; i < imgs.length; i++) { settle(imgs[i], null); }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', sweep);
    } else {
        sweep();
    }
    window.addEventListener('load', sweep);
    setTimeout(sweep, 600);
})();

(function() {
    'use strict';

    // ============================================
    // CSRF 保护：写请求自动带 X-CSRF-Token
    // ============================================
    const nativeFetch = window.fetch.bind(window);
    let csrfTokenPromise = null;

    function getCsrfToken() {
        if (!csrfTokenPromise) {
            csrfTokenPromise = nativeFetch('/api/csrf-token')
                .then(resp => resp.json())
                .then(data => data.csrf_token || '')
                .catch(() => '');
        }
        return csrfTokenPromise;
    }

    window.fetch = function(input, init) {
        init = init || {};
        const method = String(init.method || (input && input.method) || 'GET').toUpperCase();

        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
            return getCsrfToken().then(token => {
                if (token) {
                    const headers = new Headers(init.headers || {});
                    if (!headers.has('X-CSRF-Token')) {
                        headers.set('X-CSRF-Token', token);
                    }
                    init = Object.assign({}, init, {headers});
                }
                return nativeFetch(input, init);
            });
        }

        return nativeFetch(input, init);
    };

    // ============================================
    // 1. 主题管理
    // ============================================

    // 根据系统主题判断
    function getSystemTheme() {
        return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }

    // 应用主题（通用）
    function applyTheme(theme) {
        const body = document.body;
        if (theme === 'light') {
            body.classList.add('light-mode');
            body.classList.remove('dark-mode');
        } else {
            body.classList.add('dark-mode');
            body.classList.remove('light-mode');
        }
    }

    // 从服务器获取并应用主题
    function loadAndApplyTheme() {
        fetch('/config/get')
            .then(res => res.json())
            .then(config => {
                let theme = config.theme || 'dark';
                if (theme === 'auto') {
                    theme = getSystemTheme();
                }
                localStorage.setItem('theme', theme);
                applyTheme(theme);
            })
            .catch(err => {
                console.error('获取主题配置失败:', err);
                applyTheme('dark');
            });
    }

    // 监听系统主题变化
    function watchSystemTheme() {
        const darkModeQuery = window.matchMedia('(prefers-color-scheme: dark)');
        darkModeQuery.addEventListener('change', () => {
            fetch('/config/get')
                .then(res => res.json())
                .then(config => {
                    if (config.theme === 'auto') {
                        const theme = getSystemTheme();
                        applyTheme(theme);
                    }
                })
                .catch(err => console.error('检查主题配置失败:', err));
        });
    }


    // ============================================
    // 2. 通知系统（增强版）
    // ============================================

    function showNotification(message, type = 'info') {
        // 检查是否已有通知容器
        let container = document.getElementById('notificationContainer');
        if (!container) {
            container = document.createElement('div');
            container.id = 'notificationContainer';
            container.className = 'notification-container';
            document.body.appendChild(container);
            
            // 添加样式（如果还没有）
            if (!document.getElementById('notificationStyles')) {
                const style = document.createElement('style');
                style.id = 'notificationStyles';
                style.textContent = `
                    .notification-container {
                        position: fixed;
                        top: 20px;
                        right: 20px;
                        z-index: 9999;
                        display: flex;
                        flex-direction: column;
                        gap: 10px;
                        max-width: 400px;
                    }
                    .notification {
                        padding: 12px 20px;
                        border-radius: 8px;
                        color: white;
                        font-size: 14px;
                        box-shadow: 0 4px 12px rgba(0,0,0,0.15);
                        animation: slideIn 0.3s ease;
                        cursor: pointer;
                        display: flex;
                        align-items: center;
                        gap: 10px;
                    }
                    .notification.success { background: #48bb78; }
                    .notification.error { background: #f56565; }
                    .notification.warning { background: #ed8936; }
                    .notification.info { background: #4299e1; }
                    
                    @keyframes slideIn {
                        from { transform: translateX(100%); opacity: 0; }
                        to { transform: translateX(0); opacity: 1; }
                    }
                    @keyframes slideOut {
                        from { transform: translateX(0); opacity: 1; }
                        to { transform: translateX(100%); opacity: 0; }
                    }
                `;
                document.head.appendChild(style);
            }
        }
        
        const icons = { 
            success: '✅', 
            error: '❌', 
            warning: '⚠️',
            info: 'ℹ️' 
        };
        
        const notification = document.createElement('div');
        notification.className = `notification ${type}`;
        const iconSpan = document.createElement('span');
        iconSpan.textContent = icons[type] || 'ℹ️';
        const messageSpan = document.createElement('span');
        messageSpan.textContent = message;
        notification.appendChild(iconSpan);
        notification.appendChild(messageSpan);
        notification.onclick = () => {
            notification.style.animation = 'slideOut 0.3s ease';
            setTimeout(() => notification.remove(), 300);
        };
        
        container.appendChild(notification);
        
        // 自动消失
        setTimeout(() => {
            if (notification.parentNode) {
                notification.style.animation = 'slideOut 0.3s ease';
                setTimeout(() => notification.remove(), 300);
            }
        }, 4000);
    }

    // ============================================
    // 3. 打开文件（通用）
    // ============================================

    function openFile(filePath, options) {
        const loadingOverlay = document.getElementById('loadingOverlay');
        if (loadingOverlay) loadingOverlay.style.display = 'flex';
        
        // 各页面传进来的可能是已编码的 %XX，也可能是原始中文路径。
        // 以前用「字符串里有没有 %」判断，文件名带 % 时（如 100%纯爱.txt）会误判；
        // 现在改成「能不能解出不一样的东西」：解得开且变了 = 已编码，否则自己编。
        let encodedPath;
        try {
            const decoded = decodeURIComponent(filePath);
            encodedPath = (decoded !== filePath) ? filePath : encodeURIComponent(filePath);
        } catch (e) {
            // 含裸 % 解不开，按原始路径处理
            encodedPath = encodeURIComponent(filePath);
        }
        
        // highlight=true 时后端会额外拼 EmEditor 的 /mf 高亮宏；
        // 不传则保持原来的纯打开行为，其他页面的调用点不受影响。
        const init = {method: 'POST'};
        if (options && options.highlight) {
            init.headers = {'Content-Type': 'application/json'};
            init.body = JSON.stringify({highlight: true});
        } else if (options && options.line) {
            // 章节检测页的行号按钮：让 EmEditor 用 /l 直接跳到那一行
            init.headers = {'Content-Type': 'application/json'};
            init.body = JSON.stringify({line: options.line});
        }
        fetch(`/open_file_ajax/${encodedPath}`, init)
            .then(response => {
                if (!response.ok) {
                    throw new Error(`HTTP error! status: ${response.status}`);
                }
                return response.json();
            })
            .then(data => {
                if (loadingOverlay) loadingOverlay.style.display = 'none';
                if (data.success) {
                    showNotification('文件已打开', 'success');
                } else {
                    showNotification(`打开失败：${data.error || '未知错误'}`, 'error');
                }
            })
            .catch(error => {
                if (loadingOverlay) loadingOverlay.style.display = 'none';
                console.error('打开文件失败:', error);
                showNotification(`请求失败：${error.message}`, 'error');
            });
    }


    // ============================================
    // 3. 加载动画
    // ============================================

    function showLoading(show) {
        const overlay = document.getElementById('loadingOverlay');
        if (overlay) {
            overlay.style.display = show ? 'flex' : 'none';
        }
    }

    // ============================================
    // 4. 轮播图（背景图片轮播）
    // ============================================

    const CAROUSEL_CONFIG = {
        imageCount: 50,
        imagePrefix: '/static/images/header-bg-',
        imageSuffix: '.webp',
        intervalTime: 8000,
        transitionDuration: 1200,
        borderRadius: '15px'
    };

    let cachedImages = null;
    let currentImageIndex = -1;
    let slideshowInterval = null;
    let isTransitioning = false;

    // 生成候选图片列表
    function generateCandidateImages() {
        const images = [];
        for (let i = 1; i <= CAROUSEL_CONFIG.imageCount; i++) {
            images.push(`${CAROUSEL_CONFIG.imagePrefix}${i}${CAROUSEL_CONFIG.imageSuffix}`);
        }
        return images;
    }

    // 检查单张图片是否存在
    function imageExists(url) {
        return new Promise((resolve) => {
            const img = new Image();
            img.onload = () => resolve(true);
            img.onerror = () => resolve(false);
            img.src = url;
        });
    }

    // 批量检测图片存在性
    async function getExistingImages() {
        if (cachedImages) return cachedImages;
        
        const candidates = generateCandidateImages();
        const existing = [];
        
        // 分批检测，避免同时发送太多请求
        const batchSize = 10;
        for (let i = 0; i < candidates.length; i += batchSize) {
            const batch = candidates.slice(i, i + batchSize);
            const results = await Promise.all(batch.map(async (url) => {
                if (await imageExists(url)) return url;
                return null;
            }));
            existing.push(...results.filter(url => url !== null));
        }
        
        cachedImages = existing;
        return existing;
    }

    // 创建背景容器
    function getBackgroundContainer(header) {
        let container = header.querySelector('.header-bg-container');
        if (!container) {
            container = document.createElement('div');
            container.className = 'header-bg-container';
            container.style.cssText = `
                position: absolute;
                top: 0;
                left: 0;
                width: 100%;
                height: 100%;
                overflow: hidden;
                z-index: 0;
                border-radius: ${CAROUSEL_CONFIG.borderRadius};
            `;
            
            const bg1 = document.createElement('div');
            const bg2 = document.createElement('div');
            bg1.className = 'header-bg-layer header-bg-layer-1';
            bg2.className = 'header-bg-layer header-bg-layer-2';
            bg1.style.cssText = bg2.style.cssText = `
                position: absolute;
                top: 0;
                left: 0;
                width: 100%;
                height: 100%;
                background-size: cover;
                background-position: center;
                background-repeat: no-repeat;
                transition: opacity ${CAROUSEL_CONFIG.transitionDuration}ms ease-in-out;
                opacity: 0;
                border-radius: ${CAROUSEL_CONFIG.borderRadius};
            `;
            
            container.appendChild(bg1);
            container.appendChild(bg2);
            
            if (getComputedStyle(header).position === 'static') {
                header.style.position = 'relative';
            }
            header.style.borderRadius = CAROUSEL_CONFIG.borderRadius;
            header.style.overflow = 'hidden';
            
            header.insertBefore(container, header.firstChild);
            
            header.bgLayers = {
                container: container,
                layer1: bg1,
                layer2: bg2,
                activeLayer: 1
            };
        }
        return header.bgLayers;
    }

    // 淡入背景图片
    function fadeInBackground(layers, imageUrl, targetLayer) {
        return new Promise((resolve) => {
            const img = new Image();
            img.onload = () => {
                targetLayer.style.backgroundImage = `url('${imageUrl}')`;
                setTimeout(() => {
                    targetLayer.style.opacity = '1';
                    setTimeout(resolve, CAROUSEL_CONFIG.transitionDuration);
                }, 50);
            };
            img.onerror = () => {
                console.error(`图片加载失败: ${imageUrl}`);
                resolve();
            };
            img.src = imageUrl;
        });
    }

    // 切换背景图片
    async function switchBackground(layers, newImageUrl) {
        if (isTransitioning) return;
        isTransitioning = true;
        
        const activeLayer = layers.activeLayer === 1 ? layers.layer1 : layers.layer2;
        const inactiveLayer = layers.activeLayer === 1 ? layers.layer2 : layers.layer1;
        
        const img = new Image();
        img.onload = () => {
            inactiveLayer.style.backgroundImage = `url('${newImageUrl}')`;
            inactiveLayer.style.opacity = '0';
            void inactiveLayer.offsetHeight;
            activeLayer.style.opacity = '0';
            inactiveLayer.style.opacity = '1';
            layers.activeLayer = layers.activeLayer === 1 ? 2 : 1;
            setTimeout(() => {
                isTransitioning = false;
            }, CAROUSEL_CONFIG.transitionDuration);
        };
        img.onerror = () => {
            console.error(`图片加载失败: ${newImageUrl}`);
            isTransitioning = false;
        };
        img.src = newImageUrl;
    }

    // 获取下一张随机图片
    function getNextRandomImage(images) {
        if (images.length === 0) return null;
        if (images.length === 1) return images[0];
        let newIndex;
        do {
            newIndex = Math.floor(Math.random() * images.length);
        } while (newIndex === currentImageIndex);
        currentImageIndex = newIndex;
        return images[currentImageIndex];
    }

    // 启动幻灯片
    function startSlideshow(header, images, intervalTime = CAROUSEL_CONFIG.intervalTime) {
        if (slideshowInterval) {
            clearInterval(slideshowInterval);
        }
        const layers = getBackgroundContainer(header);
        slideshowInterval = setInterval(async () => {
            if (!header.isConnected) {
                clearInterval(slideshowInterval);
                return;
            }
            const nextImage = getNextRandomImage(images);
            if (nextImage) {
                await switchBackground(layers, nextImage);
            }
        }, intervalTime);
    }

    // 停止幻灯片
    

    // 初始化轮播图
    async function initCarousel(selector = '.header, .tag-manager-header', options = {}) {
        const {
            autoSlideshow = true,
            intervalTime = CAROUSEL_CONFIG.intervalTime
        } = options;
        
        const header = document.querySelector(selector);
        if (!header) {
            return;
        }
        
        try {
            const images = await getExistingImages();
            if (images.length > 0) {
                const layers = getBackgroundContainer(header);
                const randomImage = images[Math.floor(Math.random() * images.length)];
                currentImageIndex = images.indexOf(randomImage);
                
                const targetLayer = layers.layer1;
                layers.activeLayer = 1;
                await fadeInBackground(layers, randomImage, targetLayer);
                
                if (autoSlideshow) {
                    startSlideshow(header, images, intervalTime);
                }
            }
        } catch (error) {
            console.error('初始化轮播图失败:', error);
        }
    }

    // 手动切换到下一张
    

    // ============================================
    // 5. 折叠/展开卡片
    // ============================================

    function toggleCard(headerElement) {
        const card = headerElement.closest('.config-card');
        if (card) {
            card.classList.toggle('collapsed');
        }
    }

    // ============================================
    // 7. 导出/导入配置
    // ============================================

    function exportConfig(data, filename = 'config.json') {
        const dataStr = JSON.stringify(data, null, 2);
        const blob = new Blob([dataStr], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        a.click();
        URL.revokeObjectURL(url);
        showNotification('导出成功', 'success');
    }

    function importConfig(callback) {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = '.json';
        input.onchange = function(e) {
            const file = e.target.files[0];
            const reader = new FileReader();
            reader.onload = function(evt) {
                try {
                    const data = JSON.parse(evt.target.result);
                    if (callback) callback(data);
                } catch (error) {
                    showNotification('导入失败: 文件格式错误', 'error');
                }
            };
            reader.readAsText(file);
        };
        input.click();
    }

    // ============================================
    // 8. 解析逗号分隔字符串
    // ============================================

    function parseCommaString(str) {
        if (!str) return [];
        return str.split(',').map(s => s.trim()).filter(s => s);
    }

    // ============================================
    // 9. 转义HTML
    // ============================================

    function escapeHtml(text) {
        if (!text) return '';
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    // ============================================
    // 10. 暴露全局API
    // ============================================

    // 主题
    window.getSystemTheme = getSystemTheme;
    window.applyTheme = applyTheme;
    window.loadAndApplyTheme = loadAndApplyTheme;
    window.watchSystemTheme = watchSystemTheme;

    // ===== 首屏主题自动应用（2026-11-23）=====
    // 以前只有首页 / 详情 / 阅读 / 配置 / 标签 / 日志自己调了主题，
    // 媒体检测、文本体检、章节检测、重复检测等页面根本没初始化，深色下永远是浅色。
    // 这里统一兜底：先按 localStorage / 系统偏好同步上色（不闪烁），
    // DOM 就绪后再向服务器确认一次（服务器配置优先）。
    (function autoInitTheme() {
        var root = document.documentElement;
        var cached = null;
        try { cached = localStorage.getItem('theme'); } catch (e) { cached = null; }
        var isDark = cached === 'dark'
            || (!cached && window.matchMedia('(prefers-color-scheme: dark)').matches);

        function paintBody() {
            if (!document.body) return;
            document.body.classList.toggle('dark-mode', isDark);
            document.body.classList.toggle('light-mode', !isDark);
        }

        root.classList.toggle('dark-mode', isDark);
        root.classList.toggle('light-mode', !isDark);

        function settle() {
            paintBody();
            loadAndApplyTheme();
            watchSystemTheme();
        }

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', settle);
        } else {
            settle();
        }
    })();

    // 通知 & 加载 & 文件
    window.showNotification = showNotification;
    window.showLoading = showLoading;
    window.openFile = openFile;  // 只保留这一个

    // 轮播图
    window.initCarousel = initCarousel;
    
    

    // 其他
    window.toggleCard = toggleCard;
    window.exportConfig = exportConfig;
    window.importConfig = importConfig;
    window.parseCommaString = parseCommaString;
    window.escapeHtml = escapeHtml;


})();

// ===== 通用「胶囊编辑」弹窗（2026-11-23，支持多字段）=====
// 全项目统一交互：点胶囊 → 弹窗里改 / 删除 / 保存。
// 单字段：openChipEditor({ title, value, hint, onSave(v), onDelete() })
// 多字段：openChipEditor({ title, fields: [{label, value, placeholder}, ...],
//                          hint, onSave([v1, v2]), onDelete() })
// 派生规则用两个输入框，从根上免掉「箭头被删掉就解析失败」这类问题。
(function () {
    var modal = null;
    var fieldsBox, titleEl, hintEl, delBtn, saveBtn, cancelBtn, closeBtn;
    var inputs = [];
    var cb = { onSave: null, onDelete: null, originals: [] };

    function build() {
        modal = document.createElement('div');
        modal.className = 'chip-modal';
        modal.innerHTML =
            '<div class="chip-modal-card" role="dialog" aria-modal="true" aria-labelledby="chipModalTitle">' +
                '<div class="chip-modal-head">' +
                    '<h3 class="chip-modal-title" id="chipModalTitle"></h3>' +
                    '<button type="button" class="chip-modal-close" aria-label="关闭">&times;</button>' +
                '</div>' +
                '<div class="chip-modal-fields"></div>' +
                '<p class="chip-modal-hint"></p>' +
                '<div class="chip-modal-actions">' +
                    '<button type="button" class="chip-modal-del">删除</button>' +
                    '<span class="chip-modal-spacer"></span>' +
                    '<button type="button" class="chip-modal-cancel">取消</button>' +
                    '<button type="button" class="chip-modal-save">保存</button>' +
                '</div>' +
            '</div>';
        document.body.appendChild(modal);

        fieldsBox = modal.querySelector('.chip-modal-fields');
        titleEl = modal.querySelector('.chip-modal-title');
        hintEl = modal.querySelector('.chip-modal-hint');
        delBtn = modal.querySelector('.chip-modal-del');
        saveBtn = modal.querySelector('.chip-modal-save');
        cancelBtn = modal.querySelector('.chip-modal-cancel');
        closeBtn = modal.querySelector('.chip-modal-close');

        function close() { modal.classList.remove('is-open'); }

        closeBtn.addEventListener('click', close);
        cancelBtn.addEventListener('click', close);
        modal.addEventListener('click', function (e) { if (e.target === modal) close(); });

        saveBtn.addEventListener('click', function () {
            var values = inputs.map(function (i) { return i.value.trim(); });
            for (var i = 0; i < values.length; i++) {
                if (!values[i]) { inputs[i].focus(); return; }
            }
            var fn = cb.onSave;
            var orig = cb.originals.slice();
            close();
            if (fn) fn(values.length === 1 ? values[0] : values, orig);
        });

        delBtn.addEventListener('click', function () {
            var fn = cb.onDelete;
            var orig = cb.originals.slice();
            close();
            if (fn) fn(orig.length === 1 ? orig[0] : orig);
        });

        modal.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' && e.target.tagName === 'INPUT') {
                e.preventDefault();
                saveBtn.click();
            }
        });

        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && modal.classList.contains('is-open')) close();
        });
    }

    window.openChipEditor = function (options) {
        options = options || {};
        if (!modal) build();

        var list = (options.fields && options.fields.length)
            ? options.fields
            : [{ value: options.value || '', placeholder: options.placeholder || '' }];

        fieldsBox.innerHTML = '';
        inputs = [];
        cb.originals = [];

        list.forEach(function (f) {
            var wrap = document.createElement('label');
            wrap.className = 'chip-modal-field';

            if (f.label) {
                var lab = document.createElement('span');
                lab.className = 'chip-modal-label';
                lab.textContent = f.label;
                wrap.appendChild(lab);
            }

            var inp = document.createElement('input');
            inp.type = 'text';
            inp.className = 'chip-modal-input';
            inp.value = f.value || '';
            inp.placeholder = f.placeholder || '';
            inp.autocomplete = 'off';
            wrap.appendChild(inp);

            fieldsBox.appendChild(wrap);
            inputs.push(inp);
            cb.originals.push(f.value || '');
        });

        cb.onSave = options.onSave || null;
        cb.onDelete = options.onDelete || null;
        titleEl.textContent = options.title || '编辑';
        hintEl.textContent = options.hint || '';
        hintEl.style.display = options.hint ? '' : 'none';
        delBtn.style.display = cb.onDelete ? '' : 'none';
        modal.classList.add('is-open');
        setTimeout(function () {
            if (inputs[0]) { inputs[0].focus(); inputs[0].select(); }
        }, 50);
    };
})();
