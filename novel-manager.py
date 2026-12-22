import sys
import os

# 书库体检核心模块（novel-audit/core）：集中管理媒体/文本/章节/重复检测
_AUDIT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'novel-audit')
if os.path.isdir(_AUDIT_DIR) and _AUDIT_DIR not in sys.path:
    sys.path.insert(0, _AUDIT_DIR)
try:
    import core as audit_core
except Exception as _audit_import_err:
    audit_core = None
    print(f"⚠️ 书库体检 core 模块加载失败：{_audit_import_err}")

import random
import logging
import json
import traceback
import hashlib
import time
import threading
import queue
import concurrent.futures
import re
import secrets
import mimetypes
import codecs
import tempfile
import zlib
import chardet
import subprocess
from bisect import bisect_left, bisect_right
from collections import OrderedDict, Counter, defaultdict
from datetime import datetime
from html import escape as html_escape
from flask import Flask, render_template, render_template_string, request, redirect, url_for, jsonify, session, send_file, send_from_directory, g
import psutil

image_cache = OrderedDict()
_JSON_WRITE_LOCK = threading.Lock()

# ===================== 彩色输出支持 =====================
class Colors:
    """控制台颜色代码"""
    HEADER = '\033[95m'
    BLUE = '\033[94m'
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'

def cprint(text, color='GREEN', bold=False, end='\n'):
    """彩色打印（自动检测终端支持）"""
    if sys.platform == 'win32':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            use_color = True
        except Exception:
            use_color = False
    else:
        use_color = hasattr(sys.stdout, 'isatty') and sys.stdout.isatty()
    
    if use_color:
        color_code = getattr(Colors, color, Colors.GREEN)
        bold_code = Colors.BOLD if bold else ''
        print(f"{bold_code}{color_code}{text}{Colors.ENDC}", end=end)
    else:
        print(text, end=end)

# ===================== 数据目录配置 =====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')

if not os.path.exists(DATA_DIR):
    os.makedirs(DATA_DIR)
    print(f"✅ 已创建数据目录: {DATA_DIR}")

CONFIG_FILE = os.path.join(DATA_DIR, 'config.json')
TAG_RULES_FILE = os.path.join(DATA_DIR, 'tag_rules.json')
READING_RECORD_FILE = os.path.join(DATA_DIR, 'reading_records.json')
CACHE_FILE = os.path.join(DATA_DIR, 'novel_cache.json')
SCAN_STATS_FILE = os.path.join(DATA_DIR, 'scan_stats.json')
CHECK_CACHE_FILE = os.path.join(DATA_DIR, 'check_cache.json')
LOG_FILE = os.path.join(DATA_DIR, 'novel_manager.log')
EMOJI_MAPPING_FILE = os.path.join(DATA_DIR, 'emoji_mapping.json')
IMAGE_MAPPING_FILE = os.path.join(DATA_DIR, 'image_mapping.json')
MEDIA_IGNORE_FILE = os.path.join(DATA_DIR, 'media_ignore.json')


# ===================== 通用 JSON 文件操作 =====================
def load_json_file(file_path, default=None):
    """通用 JSON 文件加载"""
    if default is None:
        default = {}
    if os.path.exists(file_path):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"⚠️ 加载文件失败 {file_path}: {e}")
            return default
    return default


def save_json_file(file_path, data, indent=2):
    """通用 JSON 文件保存（原子写入，避免中断产生半截文件）"""
    tmp_path = f"{file_path}.tmp"
    try:
        parent = os.path.dirname(os.path.abspath(file_path))
        os.makedirs(parent, exist_ok=True)
        with _JSON_WRITE_LOCK:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=indent)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, file_path)
        return True
    except Exception as e:
        print(f"❌ 保存文件失败 {file_path}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        return False


def is_path_within(base_dir, target_path):
    """判断 target_path 是否位于 base_dir 内（防止 ../ 越界）。"""
    try:
        base = os.path.normcase(os.path.realpath(str(base_dir)))
        target = os.path.normcase(os.path.realpath(str(target_path)))
        return os.path.commonpath([base, target]) == base
    except (TypeError, ValueError):
        return False


def safe_join(base_dir, *paths):
    """在 base_dir 下安全拼接路径，越界时抛出 ValueError。"""
    target = os.path.join(base_dir, *paths)
    if not is_path_within(base_dir, target):
        raise ValueError(f"路径越界: {target}")
    return os.path.realpath(target)


def safe_basename(name):
    """只取文件名，兼容 URL/Windows 路径中的反斜杠。"""
    return os.path.basename(str(name or '').replace('\\', '/'))


# ===================== 配置加载 =====================
DEFAULT_CONFIG = {
        "novel_dir": os.path.join(os.path.expanduser("~"), "Documents", "novels"),
        "editor_path": "",
        "exclude_patterns": ["【废弃】", "【备份】", "temp_"],
        "app_host": "127.0.0.1",
        "app_port": 5000,
        "font_size": 16,
        "line_height": 1.8,
        "theme": "auto",
        "indent_paragraph": True,
        "auto_save_progress": True,
        # 滚到底无缝续读（2026-12-10）：页内默认开，跨章默认关
        "auto_next_page": True,
        "auto_next_chapter": False,
        "show_word_count": True,
        "scan_interval_hours": 0,
        "max_file_size_mb": 100,
        "scan_subdirectories": False,
        "per_page": 100,
        "words_per_page": 8000,
        # 阅读页连续几张本地配图开始改用缩略图画廊（0 = 关闭，全部保持竖向大图）
        "gallery_min_images": 3,
        "max_tags_display": 3,
        "date_format": "YYYY-MM-DD",
        "auto_scan_on_start": True,
        # 启动时预加载最近阅读的书（桌面版专属：内存充裕，开机即续读）
        "preload_recent_enabled": True,
        "preload_recent_count": 5,
        "auto_backup_enabled": True,
        "backup_interval_days": 7,
        "max_backups": 5,
        "debug_mode": False,
        "auto_tag_enabled": True,
        "enable_derived_tags": True,
        "custom_tags": [],
        "default_sort_by": "title",
        "default_sort_order": "asc",
        # —— 分元素字体：正文 + 标题 + 阅读器高亮标点（空字符串 = 跟随正文 / 沿用 CSS 默认）——
        # 对齐 Docker 版「自定义高亮标点符号字体」：每种高亮类型可单独配字体。
        "body_font_family": "",              # 正文字体（空 = 系统默认）
        "title_font_family": "'HYWenHei-55W', '汉仪文黑-55W', '汉仪文黑内置', 'Segoe UI', '微软雅黑', serif",
        "double_quote_font_family": "",   # 双引号 "「」
        "single_quote_font_family": "",   # 单引号 '『』
        "bracket_font_family": "",        # 圆括号 （）()
        "square_bracket_font_family": "", # 方头括号 【】
        "square_bracket_1_font_family": "",  # 方括号 [] ［］
        "hollow_bracket_font_family": "", # 空心括号 〖〗
        "book_font_family": "",           # 书名号 《》
        # —— 分元素 加粗/斜体：阅读页 applyHlStyle() 始终按生效值注入 font-weight / font-style（!important），
        #    由配置页 / 阅读抽屉 / localStorage 全权驱动；reader.css 高亮类不再写死字重与字形，避免两者互相打架。
        "body_bold": False,            "body_italic": False,          # 正文默认不加粗/不斜体
        "title_bold": True,            "title_italic": False,
        "double_quote_bold": False,    "double_quote_italic": False,
        "single_quote_bold": False,    "single_quote_italic": False,
        "bracket_bold": True,          "bracket_italic": False,           # 圆括号（CSS 不再写死，由配置驱动）
        "square_bracket_bold": False,  "square_bracket_italic": False,    # 方头括号（由配置驱动）
        "square_bracket_1_bold": False,"square_bracket_1_italic": False,  # 方括号（由配置驱动）
        "hollow_bracket_bold": False,  "hollow_bracket_italic": False,    # 空心括号（由配置驱动）
        "book_bold": False,            "book_italic": False,              # 书名号（由配置驱动；默认 normal，可强制 bold）
        # —— 主页书名淡色高亮词（配置页「显示配置」可改）——
        # 命中这些词的书名片段会被包成 .faint-highlight（斜体 + 灰色点线）。
        # 顺序有意义：长词放前面，避免「番外篇」先被「番外」切碎。清空 = 完全不高亮。
        "title_highlight_words": [
            "同人续写", "同人续", "同人",
            "续写", "续写版", "增容", "增容版",
            "番外篇", "番外", "特别篇", "独立篇",
            "外传", "前传", "后传",
            "修改", "加料版", "修改版",
            "改编版", "改编", "新编", "新编版",
            "扩编", "扩编版", "扩写", "扩写版", "狼增版",
            "改写版", "改写",
            "修订版", "无绿版", "非绿版", "精修版",
        ],
    }


def get_default_config():
    """返回默认配置的浅拷贝，避免调用方修改默认值。"""
    return {
        key: (value.copy() if isinstance(value, (list, dict)) else value)
        for key, value in DEFAULT_CONFIG.items()
    }


def load_config():
    """加载配置文件"""
    default_config = get_default_config()

    config = load_json_file(CONFIG_FILE, default_config)
    for key in default_config:
        if key not in config:
            config[key] = default_config[key]
    return config


CONFIG = load_config()

app = Flask(__name__, template_folder='templates')
# 桌面单人应用：模板自动重载，改 HTML 后刷新页面即生效，不用重启服务
app.config['TEMPLATES_AUTO_RELOAD'] = True

# ==================== 「返回列表」的统一出口 ====================
# 模板里手拼 "/?page=xx&search=yy" 会漏掉排序、也不做 URL 编码：按「字数倒序」翻到
# 第 3 页再进书，返回时会用默认排序重排，第 3 页内容全变，看着像回不去。
_LIST_STATE_KEYS = ('search', 'author', 'tag', 'site', 'sort', 'order')


def current_list_state():
    """当前页面上「书库列表的状态」：页码 + 筛选 + 排序。

    详情页把页码放 page=，阅读页放 list_page=，两处都认。
    """
    args = request.args
    state = {}
    page = args.get('list_page') or args.get('page')
    if page:
        state['page'] = page
    for key in _LIST_STATE_KEYS:
        value = (args.get(key) or '').strip()
        if value:
            state[key] = value
    return state


def list_back_url():
    """「返回列表」按钮统一用这个，别再在模板里手拼 query 串。

    当前 URL 里没有页码时（从收藏夹、跳转链接进来的情况），退一步看 referrer：
    来路是本站首页就把它的 query 借过来，仍能回到刚才那一页。
    """
    state = current_list_state()
    if 'page' not in state:
        referrer = request.referrer or ''
        if referrer:
            import urllib.parse as _up
            parsed = _up.urlparse(referrer)
            if parsed.netloc == request.host and parsed.path in ('', '/'):
                for key, values in _up.parse_qs(parsed.query).items():
                    if key == 'page' or key in _LIST_STATE_KEYS:
                        value = (values[0] if values else '').strip()
                        if value:
                            state[key] = value
    state.setdefault('page', 1)
    return url_for('index', **state)


app.jinja_env.globals['list_back_url'] = list_back_url


def detail_url_with_state(file_path):
    """去详情页的链接，带上当前列表状态（页码/筛选/排序）。

    随机推荐卡片这类「入口本身没有列表状态」的地方用它，
    点进去之后「返回列表」才能回到当前这一页。
    """
    return url_for('novel_detail', file_path=file_path, **current_list_state())


def read_url_with_state(file_path, line_number=1):
    """去阅读页的链接，同样带列表状态（页码改叫 list_page）。"""
    state = current_list_state()
    page = state.pop('page', None)
    if page:
        state['list_page'] = page
    return url_for('read_chapter', file_path=file_path, line_number=line_number, **state)


app.jinja_env.globals['detail_url_with_state'] = detail_url_with_state
app.jinja_env.globals['read_url_with_state'] = read_url_with_state

app.secret_key = os.environ.get('NOVEL_MANAGER_SECRET_KEY') or secrets.token_hex(32)


@app.before_request
def csrf_protect():
    """对所有写请求做 CSRF 校验。前端 common.js 会自动带 X-CSRF-Token。"""
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return None
    if request.path == '/api/csrf-token':
        return None

    expected = session.get('csrf_token')
    provided = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token') or ''
    if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):
        return jsonify({'success': False, 'message': 'CSRF 校验失败，请刷新页面后重试'}), 403


@app.route('/api/csrf-token')
def api_csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(32)
    return jsonify({'csrf_token': session['csrf_token']})

print("📋 当前配置:")
print(f"   小说目录: {CONFIG['novel_dir']}")
print(f"   编辑器路径: {CONFIG['editor_path']}")
print(f"   服务地址: {CONFIG['app_host']}:{CONFIG['app_port']}")
print(f"   调试模式: {CONFIG['debug_mode']}")

# ==================== 预编译正则表达式 ====================
# 无序号章节名（裸词）。**唯一定义处** —— LEVEL2_PATTERN、_BARE_CH_TITLES、
# _CH_HEAD_RES、_CH_HEAD_CHARS 全部从这里派生，新增词只改这一行。
# 前端 static/js/reader/reader-ui.js 的 level2Pattern 是 JS 副本，需要手工同步。
_BARE_CHAPTER_WORDS = (
    '楔子', '引子', '引言', '前言', '前传', '外传', '后传',
    '序言', '正文', '番外', '间幕', '后记', '尾声',
)
_BARE_CHAPTER_ALT = '|'.join(_BARE_CHAPTER_WORDS)

LEVEL1_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[册集卷部]|[上下前后中终序][册集卷部])\s*[：:\s·]?\s*.*$')
LEVEL2_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[篇章]|[上下前后中终序][篇章]|' + _BARE_CHAPTER_ALT + r')\s*[：:\s·]?\s*.*$')
LEVEL3_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[节回目幕])\s*[：:\s·]?\s*.{1,30}$')
# 裸节标题：整行恰好「第X节/回/目/幕」，无后续文字。
# LEVEL3_PATTERN 末尾要求 .{1,30}，漏掉很多小说的裸「第一节/第二节」独立标题行；
# 但不能把 {1,30} 改 {0,30}——那会把正文「第三节，主角登场…」整句误判成标题。
# 严格正则单独兜底：要求整行结束，绝不吃句子（2026-12-16，与 NAS 版同步）。
BARE_LEVEL3_PATTERN = re.compile(r'^\s*第(?:\d+|[〇零一二三四五六七八九十百千万]+)[节回目幕]\s*[：:]?\s*$')
def is_level3(line_clean):
    return bool(LEVEL3_PATTERN.match(line_clean) or BARE_LEVEL3_PATTERN.match(line_clean))

# ===================== 日志配置 =====================
DEBUG_MODE = CONFIG.get('debug_mode', False) or os.environ.get('DEBUG_MODE', 'false').lower() == 'true'

# 日志文件滚动：单文件最大 5MB，保留 3 个备份（防止无限膨胀）
from logging.handlers import RotatingFileHandler
handlers = [RotatingFileHandler(LOG_FILE, encoding='utf-8', maxBytes=5 * 1024 * 1024, backupCount=3)]
if DEBUG_MODE:
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.DEBUG)
    handlers.append(console_handler)
    print("🔧 调试模式已启用，控制台输出可见")

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=handlers
)
logger = logging.getLogger(__name__)

# 🔥 屏蔽 werkzeug 自带的访问日志（改为下方自定义的、更有用的访问日志）
logging.getLogger('werkzeug').setLevel(logging.WARNING)


# ===== 自定义访问日志（每次请求记录 方法/路径/状态码/耗时/IP）=====
# 2026-12-01 规则简化：只记「有信息量」的请求，纯读接口一律不记，不再逐个加名单。
#   - GET 且返回 JSON 的数据读取（/config/get、/api/*、轮询等，不管理路径怎么命名）→ 不记
#   - GET 返回 HTML 的才是真·打开页面 → 记
#   - POST 等写操作 → 照常记
#   - 出错(≥400) → 必记，升为 WARNING
_ACCESS_LOG_EXCLUDES = ('/static/', '/logs', '/logs/download', '/favicon.ico')


def _is_access_log_noise(path, method, response):
    if path.startswith(_ACCESS_LOG_EXCLUDES):
        return True
    # 出错的请求永远要记，不静音
    if response.status_code >= 400:
        return False
    # 成功的 GET 里，返回 JSON 的都是数据读取（项目接口前缀不统一，不能按 /api/ 判断）
    if method == 'GET' and response.mimetype == 'application/json':
        return True
    return False

@app.before_request
def _log_request_start():
    g.request_start = time.time()

@app.after_request
def log_request(response):
    try:
        path = request.path
        if not _is_access_log_noise(path, request.method, response):
            duration_ms = int((time.time() - getattr(g, 'request_start', time.time())) * 1000)
            msg = (f"访问 {request.method} {path} -> {response.status_code} "
                   f"({duration_ms}ms) IP={request.remote_addr}")
            if response.status_code >= 400:
                logger.warning(msg)
            else:
                logger.info(msg)
    except Exception:
        pass
    return response

print(f"程序启动时间: {datetime.now()}")
print(f"当前工作目录: {os.getcwd()}")
print(f"调试模式: {DEBUG_MODE}")

# ==================== 加载标签规则 ====================
def load_tag_rules():
    """加载标签规则配置文件（包含关键词）"""
    DEFAULT_KEYWORDS = [
        "连载", "完结", "太监", "断更", "番外", "同人", "原创", "翻译", "改编",
        "都市", "校园", "职场", "官场", "仙侠", "玄幻", "奇幻", "武侠", "穿越",
        "末世", "无限流", "恐怖", "悬疑", "纯爱", "出轨"

    ]
    DEFAULT_ALIASES = {
        "完结": ["完"],
        "连载": ["连载中", "更新中"],
        "太监": ["断更", "烂尾"]
    }
    DEFAULT_IMPLICATIONS = {
        "后宫": ["一男多女"],
        "百合": ["女同"],
        "催眠": ["精神控制"],
        "穿越": ["重生"],
        "重生": ["穿越"],
        "无限流": ["末世", "异界"],
        "异界": ["无限流", "末世"],
        "末世": ["无限流", "异界"],
        "恐怖": ["悬疑"],
        "悬疑": ["恐怖"]}
    
    DEFAULT_NEGATION_PATTERNS = []
    
    default_rules = {
        "implications": DEFAULT_IMPLICATIONS,
        "aliases": DEFAULT_ALIASES,
        "keywords": DEFAULT_KEYWORDS,
        "negation_patterns": DEFAULT_NEGATION_PATTERNS
    }
    
    rules = load_json_file(TAG_RULES_FILE, default_rules)
    
    for key, default in default_rules.items():
        if key not in rules or not rules[key]:
            rules[key] = default
            print(f"⚠️ {key} 字段缺失，已使用默认值")
    
    print(f"✅ 从 {TAG_RULES_FILE} 加载标签规则")
    print(f"   🔑 识别关键词: {len(rules.get('keywords', []))} 个")
    print(f"   🔗 别名映射: {len(rules.get('aliases', {}))} 组")
    print(f"   📌 派生规则: {len(rules.get('implications', {}))} 条")
    return rules


TAG_RULES = load_tag_rules()
TAG_IMPLICATIONS = TAG_RULES.get('implications', {})
TAG_ALIASES = TAG_RULES.get('aliases', {})
TAG_KEYWORDS = [str(k) for k in TAG_RULES.get('keywords', [])]

TAG_KEYWORDS_LOWER = []
TAG_ALIAS_TO_MAIN = {}


def refresh_tag_rule_caches():
    """重建标签关键词/别名查询缓存。规则变化后必须调用。"""
    global TAG_KEYWORDS_LOWER, TAG_ALIAS_TO_MAIN
    TAG_KEYWORDS_LOWER = [str(k).lower() for k in TAG_KEYWORDS]
    # 基准密度表跟着规则一起重载（新增/删除关键词后要重新统计）。
    # 本函数在 load_tag_base_density 定义之前就会被调用，这里用
    # globals().get 探针避免 NameError。
    loader = globals().get('load_tag_base_density')
    if loader:
        try:
            loader(TAG_RULES)
        except Exception:
            pass
    lookup = {}
    for main_tag, aliases in (TAG_ALIASES or {}).items():
        main = str(main_tag)
        lookup[main.lower()] = main
        for alias in (aliases or []):
            alias_text = str(alias).strip()
            if alias_text:
                lookup[alias_text.lower()] = main
    TAG_ALIAS_TO_MAIN = lookup


refresh_tag_rule_caches()

# ===== 排序规则设置 =====
if sys.platform != 'win32':
    try:
        import locale
        locale.setlocale(locale.LC_ALL, 'zh_CN.UTF-8')
        print("✅ 已设置中文排序规则")
    except Exception:
        try:
            locale.setlocale(locale.LC_ALL, 'C.UTF-8')
            print("✅ 已设置 C.UTF-8 排序规则")
        except Exception:
            print("⚠️ 无法设置 locale，将使用默认排序规则")

# ===================== 从配置文件读取设置 =====================
NOVEL_DIR = CONFIG.get('novel_dir', os.path.join(os.path.expanduser('~'), 'Documents', 'novels'))
EMEDITOR_PATH = CONFIG.get('editor_path', '')
PER_PAGE = CONFIG.get('per_page', 100)
WORDS_PER_PAGE = CONFIG.get('words_per_page', 8000)
# 「整本当一章」的书按行分页时，高亮要往前多圈这么多行：
# 页首落在跨行引号段落中间时，左引号在上一页，只高亮本页会让整段丢高亮。
# 500 行 ≈ 1.5 万字，覆盖绝大多数跨行段落，代价约多 1ms 高亮。
VIRTUAL_HIGHLIGHT_LOOKBACK = 500


def load_reading_records():
    return load_json_file(READING_RECORD_FILE, {})


def save_reading_records(records):
    return save_json_file(READING_RECORD_FILE, records)


def load_scan_stats():
    """读取上次扫描的统计信息（不存在时返回空字典）。"""
    return load_json_file(SCAN_STATS_FILE, {})


def save_scan_stats(stats, merge=True):
    """持久化扫描统计到 data/scan_stats.json。

    merge=True（默认）时与现有内容合并：增量扫描只更新 last_scan_* 等字段，
    不会把 last_full_scan_time 冲掉。置 None 的键仍然会写入（表示显式清空）。
    """
    if merge:
        merged = load_scan_stats()
        if not isinstance(merged, dict):
            merged = {}
        merged.update(stats)
        stats = merged
    return save_json_file(SCAN_STATS_FILE, stats)


def check_interrupted_scan():
    """启动时检查上次扫描是否被中断（程序退出/被杀，扫描线程随之消失）。

    扫描开始时会在 scan_stats.json 写 scan_in_progress 标记，正常结束时清除。
    如果启动时还留着它，说明上一次扫描没能跑完 —— 统计数据不可信，且
    last_scan_type 可能停在「增量」，让用户误以为全量从未执行过。
    """
    try:
        stats = load_scan_stats()
        if not isinstance(stats, dict):
            return
        pending = stats.get('scan_in_progress')
        if not pending:
            return

        started = pending.get('start_time')
        scan_type = pending.get('type') or 'unknown'
        stats['scan_in_progress'] = None
        stats['last_scan_interrupted'] = {
            'type': scan_type,
            'start_time': started,
            'detected_at': time.time(),
        }
        save_scan_stats(stats, merge=False)

        from datetime import datetime
        when = datetime.fromtimestamp(started).strftime('%Y-%m-%d %H:%M:%S') if started else '未知时间'
        label = '全量扫描' if scan_type == 'full' else '增量扫描'
        logger.warning(f"⚠️ 检测到上次{label}未完成（开始于 {when}），程序可能在扫描过程中退出")
    except Exception as e:
        logger.warning(f"检查扫描中断状态失败（已跳过）：{e}")


def get_file_hash(file_path):
    """获取文件的快速哈希"""
    try:
        stat = os.stat(file_path)
        return f"{stat.st_size}_{getattr(stat, 'st_mtime_ns', int(stat.st_mtime * 1_000_000_000))}"
    except Exception as e:
        print(f"⚠️ 获取文件哈希失败：{e}")
        return None


LINE_INDEX_STEP = 1000
LINE_INDEX_MAX = 100
LINE_BREAK_RE = re.compile(r'\r\n|\r|\n')
line_index_cache = OrderedDict()


def build_line_index(raw_data, encoding):
    """基于原始字节构建稀疏行偏移索引。

    只记录 1、1001、2001... 行的字节偏移，读取任意区间时
    从最近检查点向前扫描最多 LINE_INDEX_STEP 行，避免整本读入内存。
    """
    enc = (encoding or 'utf-8').lower()
    offsets = [0]
    line_count = 1
    n = len(raw_data)

    def _mark(offset):
        nonlocal line_count
        line_count += 1
        if line_count % LINE_INDEX_STEP == 1:
            offsets.append(offset)

    if enc.startswith('utf-16-le'):
        i = 0
        while i + 1 < n:
            a, b = raw_data[i], raw_data[i + 1]
            if a == 0x0A and b == 0x00:
                i += 2
                _mark(i)
            elif a == 0x0D and b == 0x00:
                if i + 3 < n and raw_data[i + 2] == 0x0A and raw_data[i + 3] == 0x00:
                    i += 4
                else:
                    i += 2
                _mark(i)
            else:
                i += 2
    elif enc.startswith('utf-16-be'):
        i = 0
        while i + 1 < n:
            a, b = raw_data[i], raw_data[i + 1]
            if a == 0x00 and b == 0x0A:
                i += 2
                _mark(i)
            elif a == 0x00 and b == 0x0D:
                if i + 3 < n and raw_data[i + 2] == 0x00 and raw_data[i + 3] == 0x0A:
                    i += 4
                else:
                    i += 2
                _mark(i)
            else:
                i += 2
    else:
        i = 0
        while i < n:
            b = raw_data[i]
            if b == 0x0A:
                i += 1
                _mark(i)
            elif b == 0x0D:
                if i + 1 < n and raw_data[i + 1] == 0x0A:
                    i += 2
                else:
                    i += 1
                _mark(i)
            else:
                i += 1

    return {
        'offsets': offsets,
        'line_count': line_count,
        'step': LINE_INDEX_STEP,
        'encoding': encoding or 'utf-8',
    }


def set_line_index(file_path, file_hash, raw_data, encoding):
    """构建并缓存一个文件的稀疏行索引。"""
    real_path = os.path.realpath(file_path)
    key = (real_path, file_hash)
    index = build_line_index(raw_data, encoding)
    index['file_path'] = real_path
    index['file_hash'] = file_hash
    line_index_cache[key] = index
    line_index_cache.move_to_end(key)
    while len(line_index_cache) > LINE_INDEX_MAX:
        line_index_cache.popitem(last=False)
    return index


def get_line_index(file_path, encoding=None):
    """获取行索引；缓存未命中时读取一次原始文件并构建。"""
    real_path = os.path.realpath(file_path)
    file_hash = get_file_hash(real_path)
    key = (real_path, file_hash)
    if key in line_index_cache:
        line_index_cache.move_to_end(key)
        return line_index_cache[key]

    if encoding is None:
        encoding = detect_encoding(real_path)
    with open(real_path, 'rb') as f:
        raw_data = f.read()
    return set_line_index(real_path, file_hash, raw_data, encoding)


# 行区间短期缓存：(真实路径, 文件哈希, 起始行, 结束行) -> 行列表
# 阅读页翻页、上一页/下一页、以及「预取下一章」都会命中，避免重复读同一段文件。
# 桌面版内存充裕，12 个区间约几 MB，换来翻章时不重新解析文件。
_line_range_cache = OrderedDict()
LINE_RANGE_CACHE_MAX = 12


def read_line_range(file_path, start_line, end_line, index=None, encoding=None):
    """按行读取（带短期缓存）。真正的实现是 _read_line_range_raw。"""
    index = index or get_line_index(file_path, encoding)
    key = (index.get('file_path') or os.path.realpath(file_path),
           index.get('file_hash'),
           max(1, int(start_line)),
           max(1, int(end_line)))

    hit = _line_range_cache.get(key)
    if hit is not None:
        _line_range_cache.move_to_end(key)
        return list(hit)

    lines = _read_line_range_raw(file_path, start_line, end_line, index=index, encoding=encoding)
    _line_range_cache[key] = lines
    while len(_line_range_cache) > LINE_RANGE_CACHE_MAX:
        _line_range_cache.popitem(last=False)
    return list(lines)


def _read_line_range_raw(file_path, start_line, end_line, index=None, encoding=None):
    """流式读取指定行区间（包含 start_line 和 end_line，1-based）。"""
    start_line = max(1, int(start_line))
    end_line = max(start_line, int(end_line))
    index = index or get_line_index(file_path, encoding)
    encoding = index.get('encoding') or encoding or 'utf-8'
    try:
        codecs.lookup(encoding)
    except LookupError:
        # 历史缓存里存了无效编码（如已废弃的 'prefetched' 哨兵）：
        # 丢掉行索引，按真实探测重建后再继续
        line_index_cache.pop((index.get('file_path') or os.path.realpath(file_path),
                              index.get('file_hash')), None)
        index = get_line_index(file_path)
        encoding = index.get('encoding') or 'utf-8'
    step = index.get('step', LINE_INDEX_STEP)
    offsets = index.get('offsets') or [0]
    line_count = index.get('line_count', 0)
    if start_line > line_count:
        return []
    end_line = min(end_line, line_count)

    checkpoint_idx = max(0, (start_line - 1) // step)
    if checkpoint_idx >= len(offsets):
        checkpoint_idx = len(offsets) - 1
    offset = offsets[checkpoint_idx]
    current_line = checkpoint_idx * step + 1
    lines = []
    buffer = ''
    decoder = codecs.getincrementaldecoder(encoding)(errors='ignore')

    with open(file_path, 'rb') as f:
        f.seek(offset)
        while current_line <= end_line:
            chunk = f.read(262144)
            if not chunk:
                tail = decoder.decode(b'', final=True)
                if tail:
                    buffer += tail
                if buffer or current_line <= line_count:
                    for part in LINE_BREAK_RE.split(buffer):
                        if current_line > end_line:
                            break
                        line = part
                        if current_line == 1 and line.startswith('\ufeff'):
                            line = line[1:]
                        if current_line >= start_line:
                            lines.append(line)
                        current_line += 1
                break

            buffer += decoder.decode(chunk)
            if current_line > end_line:
                break

            matches = list(LINE_BREAK_RE.finditer(buffer))
            if not matches:
                continue

            process_count = len(matches)
            if buffer.endswith('\r') and matches[-1].group() == '\r' and matches[-1].end() == len(buffer):
                process_count -= 1

            pos = 0
            for m in matches[:process_count]:
                line = buffer[pos:m.start()]
                if current_line == 1 and line.startswith('\ufeff'):
                    line = line[1:]
                if current_line >= start_line:
                    lines.append(line)
                    if current_line >= end_line:
                        return lines
                current_line += 1
                pos = m.end()
            buffer = buffer[pos:]

    return lines


def load_cache():
    """加载缓存的扫描结果"""
    global novel_data, chapter_cache, NOVEL_DIR, image_cache
    
    if not os.path.exists(CACHE_FILE):
        print(f"⚠️ 缓存文件不存在: {CACHE_FILE}")
        return False
    
    try:
        data = load_json_file(CACHE_FILE)
        if not data:
            return False
                
        loaded_novel_data = data.get('novel_data', [])
        novel_data = []
        
        for novel in loaded_novel_data:
            novel_copy = novel.copy()
            if 'file_path' in novel_copy:
                filename = os.path.basename(novel_copy['file_path'])
                abs_path = os.path.join(NOVEL_DIR, filename)
                novel_copy['file_path'] = abs_path
                
                if 'has_images' not in novel_copy:
                    image_folder = get_image_folder_for_novel(filename)
                    novel_copy['has_images'] = image_folder is not None
                    novel_copy['image_folder'] = image_folder
                
                if 'intro' not in novel_copy:
                    novel_copy['intro'] = '无简介'
            
            novel_data.append(novel_copy)
        
        loaded_chapter_cache = data.get('chapter_cache', {})
        chapter_cache = {}
        for old_path, chapters in loaded_chapter_cache.items():
            filename = os.path.basename(old_path)
            abs_path = os.path.join(NOVEL_DIR, filename)
            chapter_cache[abs_path] = chapters
        
        print(f"✅ 从缓存加载了 {len(novel_data)} 本小说，{len(chapter_cache)} 个章节信息")
        return True
        
    except Exception as e:
        print(f"⚠️ 缓存文件加载失败：{e}")
        traceback.print_exc()
        return False


def save_cache():
    """保存扫描结果到缓存（原子写入，并清理已删除文件的缓存）。"""
    global novel_data, chapter_cache, tag_parse_cache, image_cache

    try:
        active_paths = {os.path.realpath(n.get('file_path', '')) for n in novel_data if n.get('file_path')}
        active_names = {os.path.basename(p) for p in active_paths}

        relative_novel_data = []
        for novel in novel_data:
            novel_copy = novel.copy()
            if 'file_path' in novel_copy:
                novel_copy['file_path'] = os.path.basename(novel_copy['file_path'])

            image_folder = get_image_folder_for_novel(novel_copy.get('file_path', ''))
            if image_folder and is_path_within(NOVEL_DIR, image_folder):
                novel_copy['has_images'] = True
                novel_copy['image_folder'] = image_folder
            else:
                novel_copy['has_images'] = False
                novel_copy['image_folder'] = None

            if 'intro' not in novel_copy:
                novel_copy['intro'] = '无简介'

            # 字段完整：读取方默认这些键存在，缺失时运行时还要再补一次
            if 'preview' not in novel_copy:
                novel_copy['preview'] = None

            # work_id 是重命名识别的依据，缺省写 None 保持字段一致
            if 'work_id' not in novel_copy:
                novel_copy['work_id'] = None

            relative_novel_data.append(novel_copy)

        # 清理已删除文件相关的内存缓存
        for key in list(chapter_cache.keys()):
            if os.path.realpath(key) not in active_paths:
                chapter_cache.pop(key, None)
        for key in list(tag_parse_cache.keys()):
            if os.path.realpath(key) not in active_paths:
                tag_parse_cache.pop(key, None)
        for key in list(image_cache.keys()):
            if key not in active_names:
                image_cache.pop(key, None)

        # 内存里的 chapter_cache 可以放到 500 本，但磁盘只存最近 200 本 ——
        # 缓存文件从 6MB 涨到 15MB 会让启动加载明显变慢，而超过 200 本的部分
        # 命中率很低（谁也不会一天翻 300 本书），留着不划算。
        relative_chapter_cache = {}
        recent_chapters = list(chapter_cache.items())[-200:]
        for abs_path, chapters in recent_chapters:
            filename = os.path.basename(abs_path)
            if filename in active_names:
                relative_chapter_cache[filename] = chapters

        cache_data = {
            'novel_data': relative_novel_data,
        }

        # chapter_cache 是桌面版自己的运行时章节缓存，重启后用于加速首屏
        cache_data['chapter_cache'] = relative_chapter_cache

        # 缓存文件不需要人类可读的缩进，紧凑写入可显著减小 6MB+ 的缓存体积
        save_json_file(CACHE_FILE, cache_data, indent=None)
        print(f"✅ 已缓存 {len(novel_data)} 本小说，{len(chapter_cache)} 个章节信息")
    except Exception as e:
        print(f"❌ 缓存保存失败：{e}")
        traceback.print_exc()


def strip_txt_ext(filename):
    """去掉结尾的 .txt/.TXT（只去结尾，避免标题里的 .txt 被误伤）

    ⚠️ 不要用 filename.replace('.txt','')：那样 'a.txt版本.txt' 会变成
    'a版本'、'我的书.txt.txt' 会变成 '我的书'，导致配图目录名对不上。
    """
    if not filename:
        return ''
    if filename.lower().endswith('.txt'):
        return filename[:-4]
    return filename


def get_image_folder_for_novel(filename):
    """获取小说对应的配图文件夹路径（统一版本）

    ⚠️ 候选只认 *_images / *_配图。
    历史上还有第三个候选「与书名同名的目录」，但把书按目录整理时
    （NOVEL_DIR/某本书/ 下放正文），那个目录会被误判成配图文件夹，
    导致「配图」标签与前端找图路径双双出错，故移除。
    """
    if not filename:
        return None

    base_name = strip_txt_ext(filename)

    possible_folders = [
        os.path.join(NOVEL_DIR, f"{base_name}_images"),
        os.path.join(NOVEL_DIR, f"{base_name}_配图"),
    ]

    for folder in possible_folders:
        if os.path.isdir(folder):
            return folder

    return None


# ==================== 媒体类型判定（单一定义源）====================
# 「配图 / 视频 / 音频」是**文件系统存在性标记**，只能由 scan_media_types()
# 按配图目录实际内容生成，绝不能参与正文关键词匹配
# （小说正文里提到「视频」二字太常见，会把大量纯文字小说误标成「视频」）。
MEDIA_TAG_NAMES = frozenset({'配图', '视频', '音频'})

IMAGE_EXTENSIONS_ALL = frozenset({
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg', '.avif',
    '.tif', '.tiff', '.heic', '.heif',
})
VIDEO_EXTENSIONS_ALL = frozenset({
    '.mp4', '.webm', '.mov', '.avi', '.mkv', '.flv', '.wmv', '.m4v',
    '.mpg', '.mpeg', '.ts', '.m2ts', '.3gp', '.ogv',
})
AUDIO_EXTENSIONS_ALL = frozenset({
    '.mp3', '.m4a', '.m4b', '.aac', '.wav', '.flac', '.ogg', '.oga',
    '.opus', '.wma', '.ape', '.alac', '.aiff', '.aif',
})


def scan_media_types(folder_path, max_depth=3):
    """统计配图目录里实际存在的媒体类型（递归，跳过隐藏/垃圾文件）。

    旧实现只看 os.listdir 第一层 —— 配图按章节分子目录（第1章/01.jpg）时
    会整批漏掉，导致「配图」标签缺失。

    返回 {'image': bool, 'video': bool, 'audio': bool}
    """
    found = {'image': False, 'video': False, 'audio': False}
    if not folder_path or not os.path.isdir(folder_path):
        return found

    base_depth = folder_path.rstrip(os.sep).count(os.sep)
    try:
        for root, dirs, files in os.walk(folder_path):
            if root.rstrip(os.sep).count(os.sep) - base_depth >= max_depth:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in files:
                if f.startswith('.') or f.lower() in ('thumbs.db', 'desktop.ini'):
                    continue
                ext = os.path.splitext(f)[1].lower()
                if ext in IMAGE_EXTENSIONS_ALL:
                    found['image'] = True
                elif ext in VIDEO_EXTENSIONS_ALL:
                    found['video'] = True
                elif ext in AUDIO_EXTENSIONS_ALL:
                    found['audio'] = True
            if all(found.values()):
                break
    except OSError as e:
        logger.warning(f"读取配图目录失败（已跳过）: {folder_path}: {e}")

    return found


def _media_tags_from(item):
    """从条目里取出 tags 列表（兼容字符串/列表）"""
    tags = item.get('tags') or ''
    if isinstance(tags, str):
        return [t for t in re.split(r'[,，\s]+', tags) if t]
    return list(tags)


def _set_media_tags(item, media_types):
    """按实际媒体情况增删 配图/视频/音频 三个标签，其余标签顺序不动"""
    current = _media_tags_from(item)
    desired = []
    if media_types.get('image'):
        desired.append('配图')
    if media_types.get('video'):
        desired.append('视频')
    if media_types.get('audio'):
        desired.append('音频')

    result = [t for t in current if t not in MEDIA_TAG_NAMES]
    for t in desired:
        if t not in result:
            result.append(t)

    if result != current:
        item['tags'] = ','.join(result) if result else '无'


def _refresh_media_tags(item, folder_path):
    """按目录实际内容刷新媒体标签"""
    try:
        _set_media_tags(item, scan_media_types(folder_path))
    except Exception as e:
        logger.warning(f"刷新媒体标签失败（已跳过）: {folder_path}: {e}")


def _strip_media_tags(item):
    """配图目录不存在时移除三类媒体标签"""
    try:
        _set_media_tags(item, {'image': False, 'video': False, 'audio': False})
    except Exception:
        pass


def get_novel_image_info(file_path):
    """获取小说的配图信息"""
    global image_cache

    filename = os.path.basename(file_path)
    base_name = strip_txt_ext(filename)   # 只去结尾扩展名，避免标题里的 .txt 被误伤

    if base_name in image_cache:
        image_cache.move_to_end(base_name)
        return image_cache[base_name]

    image_folder = get_image_folder_for_novel(filename)

    if not image_folder:
        image_cache[base_name] = None
        return None

    info = {
        'folder': image_folder,
        'files': []
    }

    try:
        image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg'}
        for f in os.listdir(image_folder):
            ext = os.path.splitext(f)[1].lower()
            if ext in image_extensions:
                info['files'].append(f)
    except Exception as e:
        logger.error(f"读取配图信息失败: {e}")

    image_cache[base_name] = info
    return info


def is_file_readable(file_path):
    """检查文件是否可读"""
    try:
        with open(file_path, 'rb') as f:
            f.read(1)
        return True
    except Exception:
        return False


novel_data = []
chapter_cache = {}
scan_progress = {
    'total': 0,
    'current': 0,
    'status': 'idle',
    'message': '',
    'start_time': None,
    # 进度分两段：scan_dir（检查书目，增量扫描的主要耗时）→ parse（解析变化文件）
    # 百分比由接口按阶段加权，避免 total 切换导致的跳变
    'phase': '',
    'incremental': False,
}

cache = {
    'filter_options': None,
    'last_update': 0,
    'data_hash': None
}

tag_parse_cache = {}

# ==================== 后台任务 ====================
background_tasks = {}
background_tasks_lock = threading.Lock()
BACKGROUND_TASK_TTL = 3600
BACKGROUND_TASK_MAX = 20


def _cleanup_background_tasks_locked():
    now = time.time()
    stale = [
        task_id for task_id, task in background_tasks.items()
        if task.get('status') in ('completed', 'error')
        and now - task.get('updated_at', now) > BACKGROUND_TASK_TTL
    ]
    for task_id in stale:
        background_tasks.pop(task_id, None)

    if len(background_tasks) > BACKGROUND_TASK_MAX:
        ordered = sorted(background_tasks.items(), key=lambda kv: kv[1].get('updated_at', 0))
        for task_id, _ in ordered[:len(background_tasks) - BACKGROUND_TASK_MAX]:
            background_tasks.pop(task_id, None)


def create_background_task(task_type, total=0, message=''):
    task_id = secrets.token_hex(8)
    now = time.time()
    with background_tasks_lock:
        background_tasks[task_id] = {
            'id': task_id,
            'type': task_type,
            'status': 'running',
            'total': total,
            'current': 0,
            'message': message,
            'result': None,
            'error': None,
            'started_at': now,
            'updated_at': now,
            'finished_at': None,
        }
        _cleanup_background_tasks_locked()
    return task_id


def update_background_task(task_id, **fields):
    with background_tasks_lock:
        task = background_tasks.get(task_id)
        if task is None:
            return
        task.update(fields)
        task['updated_at'] = time.time()


TXT_HEALTH_SCAN_LOCK_FILE = os.path.join(tempfile.gettempdir(), 'novel_manager_library_scan.lock')


class _CrossProcessLock:
    """跨进程互斥锁：多 worker（gunicorn / 多进程）部署时也只允许一个扫描。

    以原子创建文件的方式抢锁；进程异常退出后靠过期时间自动释放，
    避免残留锁文件导致永久无法扫描。
    """

    EXPIRE_SECONDS = 900  # 超过 15 分钟视为异常残留，强制接管

    def __init__(self, path):
        self.path = path
        self.acquired = False

    def _is_expired(self):
        try:
            age = time.time() - os.path.getmtime(self.path)
            return age > self.EXPIRE_SECONDS
        except OSError:
            return False

    def acquire(self):
        for attempt in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                self.acquired = True
                return True
            except FileExistsError:
                # 残留锁且已过期：先删再抢一次
                if attempt == 0 and self._is_expired():
                    try:
                        os.remove(self.path)
                    except OSError:
                        return False
                    continue
                return False
            except OSError:
                # 无权限等异常时不阻断功能，降级为仅进程内锁
                return True
        return False

    def release(self):
        if not self.acquired:
            return
        try:
            os.remove(self.path)
        except OSError:
            pass
        self.acquired = False


def find_running_task(task_type):
    """查找指定类型中仍在运行的后台任务，返回 task_id；没有则返回 None。"""
    with background_tasks_lock:
        for task_id, task in background_tasks.items():
            if task.get('type') == task_type and task.get('status') == 'running':
                return task_id
    return None


# 四项全库检测的 task 类型 —— 同一时间只允许一项在跑（体检中心四标签共用一台机器的资源）
DETECTION_TASK_TYPES = ('media_scan_all', 'txt_health_scan_all',
                        'chapter_scan_all', 'dup_scan_all')


def find_running_detection_task(exclude_type=None):
    """查找任意一项全库检测是否在跑（可排除自己那项），返回 task_id 或 None。"""
    with background_tasks_lock:
        for task_id, task in background_tasks.items():
            if task.get('status') != 'running':
                continue
            if task.get('type') in DETECTION_TASK_TYPES and task.get('type') != exclude_type:
                return task_id
    return None


def get_background_task(task_id):
    with background_tasks_lock:
        task = background_tasks.get(task_id)
        return dict(task) if task else None


def finish_background_task(task_id, result=None, error=None):
    status = 'error' if error else 'completed'
    update_background_task(
        task_id,
        status=status,
        result=result,
        error=str(error) if error else None,
        message='任务失败' if error else '任务完成',
        finished_at=time.time(),
    )


def invalidate_filter_cache():
    """小说标签/作者/站点变化后，让筛选选项缓存立即失效。"""
    cache['filter_options'] = None
    cache['data_hash'] = None


def get_data_hash(data):
    """计算数据哈希值"""
    if not data:
        return None
    try:
        return f"{len(data)}_{os.path.getmtime(NOVEL_DIR) if os.path.exists(NOVEL_DIR) else 0}"
    except Exception:
        return f"{len(data)}_{time.time()}"


def split_author_aliases(author):
    """把「主名（马甲1,马甲2）」拆成 (主名, [马甲...])。

    元数据里同一作者的马甲统一写成：金鳞庸人（uwkuk8k,财狼少年）
    主名是括号前的部分；括号内用 , ， 、 & ＆ / ｜ 分隔都认
    （实际数据里主要是英文逗号）。

    没有括号时返回 (原串, [])。
    """
    if not author:
        return '', []

    text = str(author).strip()
    match = re.match(r'^(.*?)[（(]([^）)]*)[）)]\s*(.*)$', text)
    if not match:
        return text, []

    main = match.group(1).strip()
    inner = match.group(2).strip()
    tail = match.group(3).strip()

    if not main or not inner:
        return text, []

    aliases = [a.strip() for a in re.split(r'[,，、&＆/／|]+', inner) if a.strip()]

    if tail:
        main = f'{main} {tail}'.strip()

    return main, aliases


def author_names_of(author):
    """返回这本书涉及的全部名号：[主名, 马甲1, 马甲2...]"""
    main, aliases = split_author_aliases(author)
    if not main:
        return []
    return [main] + aliases


def build_author_identity_map(novels=None):
    """建立「任一名号 -> 该作者的全部名号」映射，用于把马甲和主名视为同一个人。

    例：{'金鳞庸人': {'金鳞庸人','uwkuk8k','财狼少年'},
         '财狼少年': {'金鳞庸人','uwkuk8k','财狼少年'}}

    这样下拉里选主名或选马甲，都能列出这个人署名的全部书。
    """
    source = novel_data if novels is None else novels
    # 先按主名把马甲并起来（同一主名在不同书里可能只写了部分马甲）
    merged = {}
    for n in source or []:
        main, aliases = split_author_aliases((n.get('author') or ''))
        if not main:
            continue
        bucket = merged.setdefault(main, set())
        bucket.add(main)
        bucket.update(aliases)

    lookup = {}
    for names in merged.values():
        for name in names:
            # 同名冲突时保留已有的（先到先得，避免来回覆盖）
            lookup.setdefault(name, names)
    return lookup

# ==================== 相似书籍推荐 ====================
# 用途：详情页 + 阅读页最后一页的「相似书籍」区块。锦上添花的功能，
# 刻意保持简单：只用书名 / 作者 / 标签，不引第三方库、不落盘、不加配置项。
#
# 取舍：宁缺毋滥 —— 分数不到阈值就不返回，调用方据此整块不渲染，
# 不拿随机书或弱标签凑数。
#
# 书名解析（parse_title_meta）解决三件事：
#   1) 系列：「系列名 + 第几部」拆开，同系列排一起、按卷次
#   2) 关系：番外 / 同人 / 外传 / 前传 / 续 单独标出，不跟原书混为一谈
#   3) 噪声：番号（FC2PPV-3179361）、原名/又名、【征文】这类尾巴不参与计算
#
# ⚠️ 冒号/下划线截出来的「系列根名」默认不可信：「XX：YY」这种修辞副标题会截出
#    两个字的假系列。只有该根名在全库出现 >= 2 次才认，否则回退完整书名。
#    「之」也当分隔符（A之B、A之C 是中文系列最常见写法），但要求前面 >= 3 字，
#    否则「重生之…」「网游之…」这种通用前缀会被错聚成一个系列。
#    实测 5355 本可聚出 300 个真系列簇（其中 20 个靠「之」聚起来）。

SIMILAR_LIMIT = 20             # 最多几条（.similar-list 有高度上限+滚动，不再靠条数压高度）
SIMILAR_THRESHOLD = 22.0       # 低于此分不展示
SIMILAR_SERIES_CAP = 8         # 同一系列最多占几条
SIMILAR_TAGS_FOR_MATCH = 6     # 只吃前 6 个高权重标签（每本中位数 46 个，全量算人人相似）
SIMILAR_GRAM_HOT_RATIO = 0.05  # 覆盖超过 5% 的二元组算热词，不进候选
SIMILAR_MIN_GRAM_HITS = 3      # 书名二元组至少命中几个才算候选

_SIM_TAIL_BRACKET_RE = re.compile(r'[（(【\[《]([^（()）【】\[\]《》]*)[）)】\]》]\s*$')
_SIM_VOLUME_RE = re.compile(r'第\s*([0-9一二三四五六七八九十百零两〇]{1,4})\s*[部卷册集篇季]')
_SIM_TRAIL_NUM_RE = re.compile(r'(?<=[\u4e00-\u9fa5])[\s·]*([0-9]{1,2})\s*$')
_SIM_CODE_RE = re.compile(r'(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{1,9})[-_ ]?([0-9]{3,})(?![0-9])')
_SIM_ALIAS_RE = re.compile(r'(?:原名|又名)\s*[:：]?\s*(.+)$')
_SIM_SEP_RE = re.compile(r'[_＿]|[:：]|—{2,}')
_SIM_CN_DIGITS = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
}
_SIM_RELATIONS = (
    ('番外', 'fanwai'), ('同人', 'tongren'), ('外传', 'waizhuan'),
    ('外篇', 'waizhuan'), ('前传', 'qianchuan'), ('后传', 'xuji'),
    ('续集', 'xuji'), ('续篇', 'xuji'),
)
_SIM_RELATION_LABEL = {
    'main': '', 'fanwai': '番外', 'tongren': '同人',
    'waizhuan': '外传', 'qianchuan': '前传', 'xuji': '续',
}
_SIM_CONTINUE_SKIP = '继续连持陆'
# 这些不是真作者，不能拿来做「同作者」匹配（否则 159 本 [不详] 会互相推荐）
_SIM_UNKNOWN_AUTHORS = {
    '', '[不详]', '【不详】', '不详', '未知作者', '未知', '匿名', '佚名', '-', '—', '无',
}


def _sim_cn_to_int(text):
    """一~九十九 的中文数字转整数；认不出返回 None。"""
    text = (text or '').strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if '十' in text:
        left, _, right = text.partition('十')
        if left and left not in _SIM_CN_DIGITS:
            return None
        if right and right not in _SIM_CN_DIGITS:
            return None
        tens = _SIM_CN_DIGITS.get(left, 1) if left else 1
        ones = _SIM_CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _SIM_CN_DIGITS.get(text)


def _sim_find_relation(text):
    """返回 (relation, 位置)，取最靠前的关系词；没找到返回 ('main', -1)。"""
    best_pos, best_rel = -1, 'main'
    for word, rel in _SIM_RELATIONS:
        pos = text.find(word)
        if pos >= 0 and (best_pos < 0 or pos < best_pos):
            best_pos, best_rel = pos, rel
    # 单字「续」：前面是 继/连/持/陆 的不算（继续、连续、持续、陆续）
    for pos, char in enumerate(text):
        if char != '续':
            continue
        prev = text[pos - 1] if pos else ''
        if prev and prev in _SIM_CONTINUE_SKIP:
            continue
        if best_pos < 0 or pos < best_pos:
            best_pos, best_rel = pos, 'xuji'
        break
    return best_rel, best_pos


def _sim_clean(text):
    """去掉空白与残留分隔符，用于书名归一化比较。"""
    return re.sub(r'[\s\u3000·・]+', '', text or '').strip('_＿-—:：')


def parse_title_meta(title):
    """把书名拆成：系列根名 / 卷次 / 关系（番外·同人·续·外传）/ 原名 / 番号。

    返回的 dict 字段始终齐全。base 只是「候选系列根名」，是否可信由调用方
    按全库频次判定（见 _build_similar_index），避免冒号截断出假系列。
    """
    raw = (title or '').strip()
    meta = {
        'raw': raw, 'base': '', 'base_full': '', 'volume': None,
        'relation': 'main', 'relation_label': '', 'aliases': [], 'code': '', 'note': '',
    }
    if not raw:
        return meta

    text = raw.replace('《', '').replace('》', '').strip()

    # 1) 尾部括号逐层剥离（最多两层）：卷次 / 原名 / 番号 / 关系词 / 题材标注
    for _ in range(2):
        match = _SIM_TAIL_BRACKET_RE.search(text)
        if not match:
            break
        inner = (match.group(1) or '').strip()
        if not inner:
            break

        consumed = False
        volume = _SIM_VOLUME_RE.search(inner)
        if volume:
            meta['volume'] = _sim_cn_to_int(volume.group(1))
            consumed = True
        elif re.fullmatch(r'[0-9]{1,2}', inner):
            meta['volume'] = int(inner)
            consumed = True
        elif inner in ('上', '中', '下'):
            meta['volume'] = {'上': 1, '中': 2, '下': 3}[inner]
            consumed = True

        if not consumed:
            alias = _SIM_ALIAS_RE.search(inner)
            if alias:
                meta['aliases'].append(alias.group(1).strip())
                consumed = True

        if not consumed and len(inner) <= 20:
            code = _SIM_CODE_RE.search(inner)
            if code:
                meta['code'] = f'{code.group(1).upper()}-{code.group(2)}'
                consumed = True

        if not consumed:
            relation, _pos = _sim_find_relation(inner)
            if relation != 'main':
                meta['relation'] = relation
                consumed = True

        if not consumed and not meta['note']:
            meta['note'] = inner

        text = text[:match.start()].strip()
        if not text:
            break

    # 2) 关系词：整段书名里再找一次（拆掉括号后可能才露出来）
    relation, _pos = _sim_find_relation(text)
    if meta['relation'] == 'main' and relation != 'main':
        meta['relation'] = relation

    # 3) 分隔符左侧 = 系列名候选
    # 「A之B、A之C」是中文系列最常见的写法（一品乱谭之影的一天 / 一品乱谭之故乡的雪），
    # 之 也要当分隔符，否则每条都是一个独立书名、永远聚不成系列。
    # 门槛比冒号/下划线（>=2）高一位：只取 2 字会把「重生之…」「网游之…」这类
    # 通用前缀错聚成系列；前置 3 字以上再配合全库频次 >=2 的双重兜底才认。
    head = text
    cut = None
    sep = _SIM_SEP_RE.search(text)
    if sep and sep.start() >= 2:
        cut = sep.start()
    zhi = text.find('之')
    if zhi >= 3 and (cut is None or zhi < cut):
        cut = zhi
    if cut is not None:
        head = text[:cut].strip()

    # 4) 卷次：「第X部」或书名尾部裸数字
    volume = _SIM_VOLUME_RE.search(head)
    if volume and meta['volume'] is None:
        meta['volume'] = _sim_cn_to_int(volume.group(1))
    head = _SIM_VOLUME_RE.sub('', head)
    trailing = _SIM_TRAIL_NUM_RE.search(head)
    if trailing:
        if meta['volume'] is None:
            meta['volume'] = int(trailing.group(1))
        head = head[:trailing.start()].strip()

    meta['base'] = _sim_clean(head)
    meta['base_full'] = _sim_clean(text)
    meta['relation_label'] = _SIM_RELATION_LABEL.get(meta['relation'], '')
    if not meta['base']:
        meta['base'] = meta['base_full']
    return meta


def _sim_grams(text, size=2):
    """中文/字母数字二元组集合，用于抓「同格式书名同族」（如番号类长标题）。"""
    cleaned = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', text or '')
    if len(cleaned) < size:
        return set()
    return {cleaned[i:i + size] for i in range(len(cleaned) - size + 1)}


def _sim_split_tags(value):
    """标签兼容字符串（缓存里是逗号分隔）和 list（内存里可能是 list）。"""
    if isinstance(value, (list, tuple, set)):
        items = [str(tag).strip() for tag in value]
    else:
        items = [tag.strip() for tag in str(value or '').split(',')]
    return [tag for tag in items if tag and tag != '无']


_similar_index_cache = {'key': None, 'data': None}


def _build_similar_index():
    """建倒排索引：系列 / 作者身份组 / 书名二元组 / 标签。全库一次，约 70ms。"""
    novels = novel_data or []
    if not novels:
        return None

    identity = build_author_identity_map(novels)
    metas = []
    base_count = {}
    for novel in novels:
        meta = parse_title_meta(novel.get('title') or '')
        metas.append(meta)
        if meta['base']:
            base_count[meta['base']] = base_count.get(meta['base'], 0) + 1

    by_series, by_author, by_gram, by_tag = {}, {}, {}, {}
    tag_sets = []
    authors = []

    for idx, (novel, meta) in enumerate(zip(novels, metas)):
        # 系列根名必须全库 >= 2 次才算数，否则用完整书名当 key（防假系列）
        series_key = meta['base'] if base_count.get(meta['base'], 0) >= 2 else meta['base_full']
        meta['series_key'] = series_key
        if series_key:
            by_series.setdefault(series_key, []).append(idx)

        names = author_names_of(novel.get('author') or '')
        group = ''
        if names and names[0] not in _SIM_UNKNOWN_AUTHORS:
            group = sorted(identity.get(names[0]) or {names[0]})[0]
            by_author.setdefault(group, []).append(idx)
        meta['author_group'] = group
        authors.append((names[0] if names else '', max(0, len(names) - 1)))

        meta['grams'] = _sim_grams(meta['raw'])
        for gram in meta['grams']:
            by_gram.setdefault(gram, []).append(idx)

        tag_set = set(_sim_split_tags(novel.get('tags'))[:SIMILAR_TAGS_FOR_MATCH])
        tag_sets.append(tag_set)
        for tag in tag_set:
            by_tag.setdefault(tag, []).append(idx)

    return {
        'novels': novels, 'metas': metas, 'base_count': base_count,
        'alias_group': identity, 'by_series': by_series, 'by_author': by_author,
        'by_gram': by_gram, 'by_tag': by_tag, 'tag_sets': tag_sets,
        'authors': authors, 'total': len(novels),
    }


def _get_similar_index():
    """索引生命周期跟着 novel_data 这个列表对象走，不落盘。

    扫描/重载缓存都是整体替换 `novel_data = [...]`（load_cache 与扫描分支都是新列表），
    所以比较对象身份 + 长度就能准确判断要不要重建，比按目录 mtime 更可靠
    （扫描只读目录，mtime 不会变）。
    """
    cached = _similar_index_cache
    data = cached['data']
    if (data is not None and data['novels'] is novel_data
            and len(data['novels']) == len(novel_data or [])):
        return data
    data = _build_similar_index()
    cached['key'] = (id(novel_data), len(novel_data or []))
    cached['data'] = data
    return data


def find_similar_novels(title, author, tags, exclude_work_id='', exclude_path='',
                        limit=SIMILAR_LIMIT):
    """找相似书籍，返回按相关度排好的 list。

    打分：系列根名相同 60 / 作者身份组相同（含马甲）30 /
          书名二元组 Jaccard ×20 / 标签 Jaccard ×15，满分 125。
    不到 SIMILAR_THRESHOLD 直接丢弃；同系列最多 SIMILAR_SERIES_CAP 条。
    """
    index = _get_similar_index()
    if not index:
        return []

    novels = index['novels']
    metas = index['metas']
    total = index['total']
    base_count = index['base_count']
    hot_limit = max(1, int(total * SIMILAR_GRAM_HOT_RATIO))

    query_meta = parse_title_meta(title)
    query_base = query_meta['base']
    query_series = query_base if base_count.get(query_base, 0) >= 2 else query_meta['base_full']
    query_grams = _sim_grams(query_meta['raw'])
    query_tags = set(_sim_split_tags(tags)[:SIMILAR_TAGS_FOR_MATCH])

    query_group = ''
    names = author_names_of(author or '')
    if names and names[0] not in _SIM_UNKNOWN_AUTHORS:
        query_group = sorted(index['alias_group'].get(names[0]) or {names[0]})[0]

    # === 候选集：系列 + 作者 + 书名二元组 + 非热标签，上限通常两三百本 ===
    candidates = set()
    if query_series:
        candidates.update(index['by_series'].get(query_series, ()))
    if query_group:
        candidates.update(index['by_author'].get(query_group, ()))

    gram_hits = {}
    for gram in query_grams:
        posting = index['by_gram'].get(gram)
        if not posting or len(posting) > hot_limit:
            continue
        for idx in posting:
            gram_hits[idx] = gram_hits.get(idx, 0) + 1
    candidates.update(idx for idx, hits in gram_hits.items() if hits >= SIMILAR_MIN_GRAM_HITS)

    for tag in query_tags:
        posting = index['by_tag'].get(tag)
        if not posting or len(posting) > hot_limit:
            continue
        candidates.update(posting)

    exclude_name = os.path.basename(exclude_path or '')
    items = []
    for idx in candidates:
        novel = novels[idx]
        if exclude_work_id and novel.get('work_id') == exclude_work_id:
            continue
        if exclude_name and os.path.basename(novel.get('file_path') or '') == exclude_name:
            continue

        meta = metas[idx]
        matched = []
        score = 0.0
        is_series = bool(query_series) and meta.get('series_key') == query_series
        if is_series:
            score += 60.0
            matched.append('series')
        else:
            other_grams = meta.get('grams') or set()
            union = len(query_grams | other_grams)
            if union:
                score += 20.0 * len(query_grams & other_grams) / union
        if query_group and meta.get('author_group') == query_group:
            score += 30.0
            matched.append('author')

        other_tags = index['tag_sets'][idx]
        union = len(query_tags | other_tags)
        common_tags = len(query_tags & other_tags)
        if union:
            score += 15.0 * common_tags / union
        if score < SIMILAR_THRESHOLD:
            continue

        labels = []
        if is_series:
            labels.append('系列' + (f'·第{meta["volume"]}部' if meta.get('volume') else ''))
        if meta['relation'] != 'main':
            labels.append(meta['relation_label'])
        if not labels:
            labels.append('同作者' if 'author' in matched else '同标签')

        author_name, alias_count = index['authors'][idx]
        items.append({
            'title': novel.get('title') or meta['raw'],
            'author': author_name or '未知作者',
            'alias_count': alias_count,
            'reason': ' · '.join(label for label in labels if label),
            'score': round(score, 1),
            'volume': meta.get('volume') or 0,
            'is_series': is_series,
            'is_main': meta['relation'] == 'main',
            'series_key': meta.get('series_key') or '',
            'file_path': (novel.get('file_path') or '').lstrip('/'),
        })

    # 系列整体排前面；系列内部按「本篇 → 卷次」，避免番外/同人把原书挤出前 3 条
    items.sort(key=lambda item: (
        0 if item['is_series'] else 1,
        0 if item['is_main'] else 1,
        item['volume'],
        -item['score'],
        item['title'],
    ))

    picked = []
    series_used = {}
    for item in items:
        if item['is_series']:
            used = series_used.get(item['series_key'], 0)
            if used >= SIMILAR_SERIES_CAP:
                continue
            series_used[item['series_key']] = used + 1
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


def build_similar_urls(items, **query):
    """给相似项补详情页链接，并带上当前列表的筛选参数（返回列表不丢状态）。"""
    clean = {key: value for key, value in query.items() if value not in (None, '', 0)}
    for item in items:
        item['detail_url'] = url_for('novel_detail', file_path=item['file_path'], **clean)
    return items

def parse_progress(filename):
    """解析文件名中的连载进度信息"""
    progress_pattern = r"【([^】]+)】"
    match = re.search(progress_pattern, filename)
    if match:
        progress_text = match.group(1).strip()
        separators = r'[+\s/、]'
        
        parts = []
        if '完' in progress_text:
            if progress_text.endswith('完'):
                main_part = progress_text[:-1]
                if main_part:
                    subparts = re.split(separators, main_part)
                    parts.extend([p for p in subparts if p])
                parts.append('完')
            elif progress_text.startswith('完'):
                parts.append('完')
                main_part = progress_text[1:]
                if main_part:
                    subparts = re.split(separators, main_part)
                    parts.extend([p for p in subparts if p])
            else:
                temp_parts = progress_text.split('完')
                for i, part in enumerate(temp_parts):
                    if part:
                        subparts = re.split(separators, part)
                        parts.extend([p for p in subparts if p])
                    if i < len(temp_parts) - 1:
                        parts.append('完')
        else:
            parts = re.split(separators, progress_text)
        
        parts = [p.strip() for p in parts if p.strip()]
        
        seen = set()
        unique_parts = []
        for p in parts:
            if p not in seen:
                seen.add(p)
                unique_parts.append(p)
        parts = unique_parts
        
        if len(parts) > 1:
            return ','.join(parts)
        else:
            return parts[0] if parts else "未知"
    
    return "未知"


def read_file_header(file_path, max_size=16384):
    """只读取文件头部"""
    try:
        with open(file_path, 'rb') as f:
            f.seek(0)
            raw_data = f.read(max_size)
        
        try:
            content = raw_data.decode('utf-8')
        except Exception:
            try:
                content = raw_data.decode('gbk')
            except Exception:
                content = raw_data.decode('utf-8', errors='ignore')
        
        if content.startswith('\ufeff'):
            content = content[1:]
        
        return content
        
    except Exception as e:
        print(f"❌ 读取文件出错：{e}")
        return None


def normalize_name(name, type='site'):
    """标准化名称"""
    if not name or name == '未知作者' or name == '未知网站' or name == '未知':
        return name
    
    if type == 'site':
        return name.strip().lower()
    if type == 'author':
        return name.lower()
    if type == 'tag':
        return name.lower()
    return name.strip()

# ==================== 预览提取函数 ====================
# 与简介提取共用同一套「元数据行 / 图片行 / 章节行」判定，避免两处规则漂移
def _clean_line(s):
    """去掉首尾空白及零宽字符（简介/预览/元数据判定统一入口）"""
    return s.strip(' \t\r\n\u3000\u200b\ufeff')


# 元数据前缀：以这些开头的内容属于文件头信息，不能当简介或正文预览
_META_PREFIXES = (
    '书名：', '书名:', '作者：', '作者:', '链接：', '链接:',
    '标签：', '标签:', '内容简介：', '内容简介:', '简介：', '简介:',
    '说明：', '说明:', '首发于', '发布于', '发表于',
    '发布：', '发布:', '首发：', '首发:', '发表：', '发表:',
    '转发：', '转发:', '独发于', '转发于',
    '分类：', '分类:', '状态：', '状态:', '字数：', '字数:',
    '更新时间', '更新：', '更新:',
    # 封面/配图标签行：内容是图片地址，不是正文
    '封面图：', '封面图:', '封面：', '封面:', '配图：', '配图:', '插图：', '插图:',
)

# [img:…] 表情/图片标记（emoji_editor_v2 生成的格式）
_IMG_MARK_RE = re.compile(r'\[\s*img\s*[:：]?[^\]]*\]', re.IGNORECASE)
# 纯装饰分隔行：----- ===== *** ++++ 之类（含全角变体）
_SEPARATOR_RE = re.compile(
    r'^[\d\s\-/\\\.=_*#~·•。・．—–─━▬■□≡█○●◎＊※◇♦♢★☆❖✧⋆✽❋⁂﹡◆♡♥✿❀🌸🌺🌻💐☀☁☂☃♪♫♩♬→←↑↓↔⇒+＋＝－＿＃｜／＼|]{2,}$'
)

# ==================== 阅读页分隔符规则（唯一来源） ====================
# 阅读页 static/js/reader/reader-ui.js 的 separatorDisplay 按下面五类判断整行符号行：
# 命中就渲染成几何图形（三点 / 四角星 / 空心菱形 / 渐隐线），不命中则原样显示成一行符号。
#
# 体检的 'separators' 项要挑的正是「不命中」的那批：整行只有符号、看着像分隔线，
# 阅读页里却是一串乱码似的字符。判定必须和前端共用这一份字符集，不要另写一套。
# !!! 改这里的字符集时：reader-ui.js 的 separatorDisplay 要同步改，
#     并把 _SEPARATOR_RULE_VERSION 加一，否则体检缓存里的旧结果会继续撒谎。
_SEPARATOR_RULE_VERSION = 1

_SEP_CH_ELLIPSIS = '…⋯'
_SEP_CH_DOT = '○●◎·•。・．'
_SEP_CH_STAR = '＊*※◇♦♢★☆❖✧⋆✽❋⁂﹡◆'
_SEP_CH_LINE = '~～—–─━▬■□≡█=＝_－＿#＃/／\\|｜+＋-'
_SEP_CH_FLOWER = '♡♥☀☁☂☃✿❀🌸🌺🌻💐♪♫♩♬→←↑↓↔⇒'
_SEP_CH_ALL = (_SEP_CH_DOT + _SEP_CH_STAR
               + _SEP_CH_LINE + _SEP_CH_FLOWER)

_SEP_ELLIPSIS_RE = re.compile(r'^(?:[%s]{2,}|\.{3,})$' % re.escape(_SEP_CH_ELLIPSIS))
_SEP_DOT_RE = re.compile(r'^[%s]{2,}$' % re.escape(_SEP_CH_DOT))
_SEP_STAR_RE = re.compile(r'^[%s]{2,}$' % re.escape(_SEP_CH_STAR))
_SEP_LINE_RE = re.compile(r'^[%s]{2,}$' % re.escape(_SEP_CH_LINE))
_SEP_FLOWER_RE = re.compile(r'^[%s]{2,}$' % re.escape(_SEP_CH_FLOWER))
# 混用兜底：任一分隔符字符凑满一行（≥2 个），前端一律按三点渲染。
# 注意不含省略号（…⋯）：前端 mixed 集合里就没有它，所以「……-」「——……」这类
# 省略号配别的符号的行前端渲染不出来，属残留 —— 这里必须跟着不认。
_SEP_MIXED_RE = re.compile(r'^[%s]{2,}$' % re.escape(_SEP_CH_ALL))

_SEP_WS_RE = re.compile(r'[\s\u3000]+')
# 含字母/数字/汉字/下划线的行是正文；先用这条廉价正则筛掉绝大多数行，再细判
_SEP_TEXTY_RE = re.compile(r'\w')
# 含引号/问号/感叹号的行是对话或语气（桌面脚本里的「B 类」），不是装饰分隔线。
# 少了这条，「“……”」这种整行无语的对话会被当成残留成百上千条报出来。
_SEP_DIALOG_RE = re.compile(r'[“”"\'‘’「」『』？！]')


def reader_separator_kind(text):
    """按阅读页口径判断整行会被渲染成哪类分隔符，不是分隔行返回 None。

    与 is_separator_line() 明确分工：那个是「元数据分隔行」的宽松版（放行数字和空白），
    给简介解析用；这里只认前端 separatorDisplay 的五类，不放行数字。
    """
    t = _SEP_WS_RE.sub('', text or '')
    if len(t) < 2:
        return None
    if _SEP_ELLIPSIS_RE.match(t):
        return 'ellipsis'
    if _SEP_DOT_RE.match(t):
        return 'dot'
    if _SEP_STAR_RE.match(t):
        return 'star'
    if _SEP_LINE_RE.match(t):
        return 'line'
    if _SEP_FLOWER_RE.match(t):
        return 'flower'
    if _SEP_MIXED_RE.match(t):
        return 'mixed'
    return None


def scan_separator_lines(content, max_items=200):
    """挑出「看着像分隔线、阅读页却当正文原样显示」的行。

    口径与桌面的 check-separator-lines.ps1 一致：
      - 已识别：命中阅读页五类，正常，只计数不报
      - 残留：整行只有符号/标点，但五类都不认 → 阅读页里就是一行乱码似的符号
    三类明确不报：含数字的（'＊＊＊7＊＊' 那种多半是人工编号残留，误报率高，
    要查用脚本的 C 类）、含引号/问号/感叹号的（对话或语气，脚本里的 B 类，
    「“……”」这种整行无语的对白一条就能刷出几百行噪声）、含字母汉字的（正文）。
    包裹符（【……】）照样报，只提示「看内容」。
    """
    recognized = 0
    findings = []
    total = 0
    for no, raw in enumerate(content.splitlines(), 1):
        t = raw.strip()
        if len(t) < 2:
            continue
        if _SEP_TEXTY_RE.search(t):
            continue
        if _SEP_DIALOG_RE.search(t):
            continue
        kind = reader_separator_kind(t)
        if kind:
            recognized += 1
            continue
        total += 1
        if len(findings) < max_items:
            findings.append({'line': no, 'text': t[:120]})
    return {'count': total, 'items': findings,
            'truncated': total > len(findings), 'recognized': recognized}
# 纯日期行
_PURE_DATE_RE = re.compile(r'^\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日]?$')
# 日期（不要求整行）
_ANY_DATE_RE = re.compile(r'\d{4}[-/年]\d{1,2}[-/月]\d{1,2}')
_PUBLISH_WORDS = ('首发', '发布', '发表', '转发', '独发',
                  '发表于', '首发于', '发布于')


def is_meta_line(t):
    """元数据行：书名/作者/链接等前缀、纯日期、日期+发表动词、纯 URL

    注意**不包含图片行**——在简介结构里图片属于简介内容，要保留给前端渲染。
    """
    t = _clean_line(t)
    if not t:
        return False
    # 2026-12-02 空格容忍：像「简介 ：【FUNY图文】…」这种词和冒号间插了半角空格的
    # 元数据行，按去掉空格后的版本比对前缀（原始 t 仍用于其他判定）
    t_compact = t.replace(' ', '')
    for p in _META_PREFIXES:
        if t_compact.startswith(p):
            return True
    if _PURE_DATE_RE.match(t):
        return True
    if _ANY_DATE_RE.search(t) and any(k in t for k in _PUBLISH_WORDS):
        return True
    if t.startswith('http://') or t.startswith('https://'):
        return True
    return False


def is_chapter_line(t):
    """该行是否是章节标题（三级标题任一命中）"""
    t = _clean_line(t)
    if not t:
        return False
    return bool(LEVEL1_PATTERN.match(t) or
                LEVEL2_PATTERN.match(t) or
                is_level3(t))


# LEVEL2_PATTERN 里的「正文/番外/后记/尾声」是裸词 + 尾部 .*$，
# 于是「正文第一行，这是小说开头的内容。」这种正常正文也会被判定成章节标题。
# 章节扫描沿用原正则（改动会影响目录结构），但简介/预览的边界判定必须更严格，
# 否则正文第一行被当标题跳过，预览会凭空少一段。
_BARE_CH_TITLES = _BARE_CHAPTER_WORDS   # 派生自顶部唯一定义处，别在这里另起一份
# 句读符号：真正的标题不会带这些（「正文 第一章」「番外篇：xxx」都不带句子标点）
_SENTENCE_PUNCT_RE = re.compile(r'[，。！？；、,\.!\?;]')
# 句子收尾标记：「。」「；」出现即说明这是整句话，不是标题。
# 逗号/感叹号/问号不进这个集合——「引子：爱恨，一线之间」是合格标题。
_TITLE_BREAK_RE = re.compile(r'[。；;]')


def is_chapter_line_strict(t):
    """简介/预览专用的章节标题判定：避免裸词误判正文

    与 is_chapter_line 的区别：只在 LEVEL2 的裸词分支上收紧。
    「第X章 / 上篇章」这类带序号的标题照旧；裸词（正文/番外/楔子…）则要求
    该行确实像标题——要么整行就是这个裸词，要么是「正文 第一章」式的短标签，
    不能是一句带句读的正文。
    """
    t = _clean_line(t)
    if not t:
        return False
    if LEVEL1_PATTERN.match(t) or is_level3(t):
        return True
    if not LEVEL2_PATTERN.match(t):
        return False
    # 命中 LEVEL2：带序号的标题直接认定
    if re.match(r'^\s*第(?:\d+|[〇零一二三四五六七八九十百千万]+)[篇章]', t):
        return True
    if re.match(r'^\s*[上下前后中终序][篇章]', t):
        return True
    # 裸词分支：不再整行一刀切拦标点——「引子：爱恨，一线之间」这种标题带逗号
    # 太常见，一刀切会把标题判成正文，简介段就从这里一路吃到下一章去。
    stripped = t.strip(' \t：:·、-—')
    for word in _BARE_CH_TITLES:
        if stripped == word:
            return True
        if stripped.startswith(word):
            # 「楔子：老婆的出轨使我发现自己的淫妻癖」——冒号本身就是「这是标题」的强信号，
            # 冒号后的标题正文可以长一些（实测真标题 17 字）。
            # 没有冒号的「正文 第一章」式短标签仍按 8 字收紧，
            # 避免把「正文部分是…」这类正文句子吃成标题。
            had_colon = bool(re.match(rf'^{re.escape(word)}\s*[：:]', stripped))
            rest = stripped[len(word):].strip(' \t：:·、-—')
            if not rest:
                return True
            if had_colon:
                if len(rest) > 30 or _TITLE_BREAK_RE.search(rest):
                    return False
                # 结尾挂着逗号/顿号，多半是正文断行而不是标题
                if re.search(r'[，、,]$', rest):
                    return False
                return True
            if _SENTENCE_PUNCT_RE.search(rest):
                return False
            return len(rest) <= 8
    return False


# ---------- 分章排版检查（体检用）----------
# 「章节标题和正文写在同一行」会让章节列表被切碎：
#   「第六章他推开门，屋里一片漆黑。」→ 整行被当成章名，正文也少了一段
# 判据两条（任一命中即可）：
#   1. 原正则认它是章节，但 is_chapter_line_strict 不认（裸词后接句子，如「尾声位于…」）
#   2. 标题词后面还剩 >= 30 字（实测真标题最长 29 字，这类误判行最短 45 字，区间不重叠）
_CH_HEAD_RES = {
    1: re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[册集卷部]|[上下前后中终序][册集卷部])'),
    2: re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[篇章]|[上下前后中终序][篇章]|' + _BARE_CHAPTER_ALT + r')'),
    3: re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[节回目幕])'),
}
_CH_HEAD_SEP = '：:·　 \t－-—'
_CH_REST_LIMIT = 30
# 快速预筛：只有以这些字开头的行才可能是章节标题，避免每行都跑三个正则。
# 裸词首字（楔/引/前/外/后/序/正/番/间/尾）自动并入，别再手写遗漏——
# 「外传」曾经因为这里没有「外」被整类跳过（排版检测漏报）。
_CH_HEAD_CHARS = set('第上下前后中终序') | {w[0] for w in _BARE_CHAPTER_WORDS}


def _extract_chapter_candidates(content):
    """第一步：把全书的「章节候选行」挑出来。

    判据与分章器完全一致（行首命中三级章节正则之一），所以这里得到的
    就是目录里会出现的那些行；正文中顺带写到的「第三章」只要不在行首
    就不会进候选，和分章口径保持一致。

    返回 [(行号, 整行文本, 标题词, 标题词后剩余字数, 级别)]。
    级别：1=册/卷部，2=章/篇/番外等裸词，3=节/回/目/幕。
    """
    out = []
    for lineno, raw in enumerate(content.split('\n'), 1):
        t = raw.strip()
        if not t or len(t) > 200:
            continue
        if t[0] not in _CH_HEAD_CHARS:
            continue
        if not (LEVEL1_PATTERN.match(t) or LEVEL2_PATTERN.match(t) or is_level3(t)):
            continue
        head = ''
        rest_len = 0
        level = 2
        for lv in (1, 2, 3):
            m = _CH_HEAD_RES[lv].match(t)
            if m:
                head = m.group(0).strip()
                rest_len = len(t[m.end():].strip(_CH_HEAD_SEP))
                level = lv
                break
        out.append((lineno, t, head, rest_len, level))
    return out


def detect_chapter_layout_issues(content, max_items=20, rest_limit=None,
                                 rest_limits=None, stats=None):
    """找出「章节标题和正文写在同一行」的疑似排版问题。

    两步走，不再有「每本只扫前 N 行」的上限：
      1. _extract_chapter_candidates 把全书的章节候选行提出来；
      2. 逐条判断候选是否合规（标题词后还剩多少字、有没有句号）。

    为什么敢扫全文：这一步只是逐行匹配三个行首正则，13MB / 5.5 万行的书
    实测约 20ms；而缺号检测（detect_chapter_missing）本来就要扫全文
    （20 万行上限），两者同一量级，全量体检不会因此慢一个档次。
    早期设行数上限是怕慢，代价是书尾的排版问题一律漏报，不划算。

    rest_limit 默认 _CH_REST_LIMIT（30 字），三级标题共用一个阈值，
    由前端高级设置传入，范围在 _clamp_layout_opts 里夹紧。
    rest_limits 可传 {'lv1': n, 'lv2': n, 'lv3': n} 按标题级别分别设限：
      lv1=册/卷部，lv2=章/篇/番外等裸词，lv3=节/回/目/幕；
    某级没传或非法时回落到 rest_limit。裸词标题按 lv2 的阈值算。

    返回 [{'line', 'head', 'rest_len', 'level', 'text', 'reason'}]，最多 max_items 条。
    stats 传入 dict 时回填 {'chapter_count': 识别到的章节候选数}，供前端展示
    「全书识别 N 个章节」，解释为什么没报问题。
    """
    base = rest_limit if isinstance(rest_limit, int) and rest_limit > 0 else _CH_REST_LIMIT

    def _limit_for(key):
        if isinstance(rest_limits, dict):
            v = rest_limits.get(key)
            if isinstance(v, int) and v > 0:
                return v
        return base

    limits = {1: _limit_for('lv1'), 2: _limit_for('lv2'), 3: _limit_for('lv3')}
    candidates = _extract_chapter_candidates(content)
    if isinstance(stats, dict):
        stats['chapter_count'] = len(candidates)
    problems = []
    total_found = 0
    for lineno, t, head, rest_len, level in candidates:
        limit = limits.get(level, _CH_REST_LIMIT)
        if head in _BARE_CH_TITLES:
            # 裸词（番外/后记/尾声/引子/前言…）后面带文字本身就是常见标题写法，
            # 「番外小剧场（5）LOL同人剧NBOL」「后记 二〇一五年冬」都不是排版问题。
            # is_chapter_line_strict 那条「词后不超过 8 字」对它们太紧，误报很多，
            # 这里只用两条判据：
            #   ① 行内出现句号 —— 真标题不会用句号断句，这是「尾声位于…村。这里的…」
            #   ② 词后字数达到阈值 —— 标题不会这么长
            has_period = '。' in t
            if not has_period and rest_len < limit:
                continue
            reason = ['裸词后接句子'] if has_period else []
        else:
            strict_ok = is_chapter_line_strict(t)
            if strict_ok and rest_len < limit:
                continue
            reason = [] if strict_ok else ['裸词后接句子']

        if rest_len >= limit:
            reason.append('标题词后 %d 字' % rest_len)
        # 超过 max_items 只停止收集、不停止遍历：总数要准，界面上才知道
        # 「还有 N 处没列出来」（以前直接 break，看起来像全书只有 20 处）
        total_found += 1
        if len(problems) < max_items:
            problems.append({
                'line': lineno,
                'head': head,
                'rest_len': rest_len,
                'level': level,
                'text': t,
                'reason': '、'.join(reason),
            })

    if isinstance(stats, dict):
        stats['layout_total'] = total_found
    return problems


# ---------- 章节序号连续性检查（缺号 / 重号 / 序号回退）----------
# 「第12章」「第十二章」都算；楔子/番外/序言这类没有序号的标题不参与编号。
# 只看「第N<单位>」开头、且整行不长的行：正文里"他翻了翻第三章"这种引用
# 一般不以「第」开头，即便开头也往往带句读，靠长度上限再挡一道。
# 抓一行里的所有「第N<单位>」：既用于行首判定，也用来数一行有几个章号
_CH_NUM_ANY_RE = re.compile(
    r'第\s*(\d+|[〇零一二三四五六七八九十百千万两]+)\s*([册集卷部篇章回节目幕])'
)
# 合并章节的编号连接符：「第0052章～第0053章」「第12章-第13章」
_CH_RANGE_SEP_RE = re.compile(r'^\s*[～~\-－—–至到]?\s*$')
# 标题里的分隔符（不含范围符）：「第43章·第二回合」的两段之间只隔了「·」
_CH_TITLE_SEP_RE = re.compile(r'^[\s：:·、\-—－~～]*$')
# 一行覆盖多章的范围写法：「第0052章～第0053章」「第52-53章」「第52～55章」
_CH_NUM_RANGE_RE = re.compile(
    r'第\s*(\d+|[〇零一二三四五六七八九十百千万两]+)\s*[册集卷部篇章回节目幕]?\s*'
    r'[～~\-－—–至到]\s*(?:第\s*)?'
    r'(\d+|[〇零一二三四五六七八九十百千万两]+)\s*([册集卷部篇章回节目幕])'
)
_CH_RANGE_SPAN_MAX = 50      # 范围写法的跨度上限，防「第1章到第9999章」这种
_CN_NUM_VAL = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}
_CN_NUM_UNIT = {'十': 10, '百': 100, '千': 1000}
_CH_UNIT_LEVEL = {
    '册': 1, '集': 1, '卷': 1, '部': 1,
    '篇': 2, '章': 2,
    '回': 3, '节': 3, '目': 3, '幕': 3,
}
_CH_NUM_LINE_MAX = 60        # 带序号标题行的长度上限，超过就当正文引用不算章名
_CH_WEAK_PUNCT = '。，；'     # 句子标点：出现在以「第N章」开头的行里，多半是正文（降级为弱候选）
_CH_MISSING_LINES_MAX = 200000  # 序号扫描的行数上限（普通小说远达不到）
_CH_GAP_LIST_MAX = 50        # 一本最多列 50 个缺号段，避免「第1章跳到第9999章」刷爆页面
_CH_GAP_RANGE_MAX = 30       # 单段缺号最多展开列出 30 个具体数字


_CH_SPLIT_MARKS = ('上', '下', '中', '续', '前', '后', '一', '二', '三')
_CH_SUBNUM_RE = re.compile(r'[（(]\s*[0-9一二三四五六七八九十]+\s*[）)]')

# 标题里常引用别的章：「第02章：主题摄影（《贤妻悲鸣》第九章同人）」
# 「第十章：…（我觉得这个标题还是弄到第十章好一点）」。这些括号里的章号
# 不是本章编号，混进来会让整行被当成「一行两章」而丢弃，从而误报缺号。
_CH_BRACKET_PAIRS = {'（': '）', '(': ')', '【': '】', '[': ']',
                     '《': '》', '〈': '〉', '「': '」', '『': '』'}


def _bracket_spans(text):
    """返回文中括号区间的 [(起, 止)]，未闭合的开括号一直算到行尾。"""
    spans, stack = [], []
    for i, ch in enumerate(text):
        if ch in _CH_BRACKET_PAIRS:
            stack.append((ch, i))
        elif stack and _CH_BRACKET_PAIRS.get(stack[-1][0]) == ch:
            spans.append((stack.pop()[1], i))
    spans.extend((open_i, len(text)) for _, open_i in stack)
    return spans


def _is_merged_chapter(text, matches):
    """「第0052章～第0053章·性起（三）」是不是合并章节（一行覆盖多个编号）。

    连接处只允许空白或范围符；「第三章讲的是第五章的事」中间有实词，判为正文。
    """
    for i in range(1, len(matches)):
        between = text[matches[i - 1].end():matches[i].start()]
        if not _CH_RANGE_SEP_RE.match(between):
            return False
    return True


# 「续一」「再续」「续3」这类续写标记
_CH_CONT_RE = re.compile(r'^(?:再)?(?:续|接上|承接)[一二三四五六七八九十0-9]*$')
_CH_CONT_NUM_RE = re.compile(r'^(.*?)(?:再)?续([一二三四五六七八九十0-9]+)$')
# 只取章号本身（用于判断「整行除了章号只剩续写标记」）
_CH_HEAD_ONLY_RE = re.compile(
    r'^\s*第\s*(?:\d+|[〇零一二三四五六七八九十百千万两]+)\s*[册集卷部篇章回节目幕]\s*[：:·、\-—　 ]*')


# 结尾的「28天」「26-23天」「第四十天」这类进度标记（必须带时间单位，避免把「b2」也算进来）
_CH_NUMTAIL_RE = re.compile(
    r'[\d〇零一二三四五六七八九十百千万两]+'
    r'(?:\s*[-—~～至到]\s*[\d〇零一二三四五六七八九十百千万两]+)?'
    r'\s*[天日周月年岁号]$')


def _numeric_tail_key(text):
    """去掉结尾的进度数字（必须带天/日/周/月/年/岁/号），返回主体。

    「第三十一章：倒计时26-23天」→「第三十一章：倒计时」；
    「第2章 b2」不会被剥（2 后面没有单位），仍按两章处理。
    """
    key = text.strip()
    for _ in range(6):
        new = _CH_NUMTAIL_RE.sub('', key).strip(' 　:：·、-—')
        if new == key or len(new) < 5:
            break
        key = new
    return key


def _bracket_tail(text):
    """把标题拆成 (括号前主体, 括号内说明)。尾部没有括号则返回 None。"""
    spans = _bracket_spans(text)
    if not spans:
        return None
    start, end = spans[-1]
    if text[end + 1:].strip(' 　:：、-—·'):
        return None                     # 括号后面还有字，不算尾部说明
    return text[:start].strip(' 　:：、-—·'), text[start + 1:end].strip()


# 「第N章：第M节」——章标题里带节号，说明这一章被拆成多节
_CH_SECONDARY_RE = re.compile(
    r'^[\s：:·、\-—]*第\s*(?:\d+|[〇零一二三四五六七八九十百千万两]+)\s*[节回幕目]')


def _has_section_marker(text):
    """章号后面紧跟着「第M节/第M回」，说明这是同一章里的小节标题。"""
    m = _CH_HEAD_ONLY_RE.match(text)
    rest = text[m.end():] if m else text
    return bool(_CH_SECONDARY_RE.match(rest))


def _is_continue_only(text):
    """整行除了章号就只剩「续一 / 再续」这类续写标记。"""
    m = _CH_HEAD_ONLY_RE.match(text)
    rest = text[m.end():] if m else text
    return bool(_CH_CONT_RE.match(rest.strip(' 　:：、-—()（）【】[]·')))


def _continue_series(text):
    """「…续一」「…续三」→ (去掉序号的共同主体, 序号)；不是续写标记返回 None。"""
    m = _CH_CONT_NUM_RE.match(text.strip())
    if not m:
        return None
    return m.group(1).strip(' 　:：、-—·'), m.group(2)


def is_split_title(a, b):
    """同号两行是否只是同一章的分节（不算重号）。

    认五种写法，其余一概算真重号：
      「第一章 上 / 第一章 下」——尾巴是分节词
      「第186章·（1）新人 / 第186章·（2）妹妹」——两行都带括号小节号
      「第十八章：第二周（第一天）/（第二天）」——括号前完全相同、括号里说明不同
      「第二十八章：布局 / 布局续一」「…续三 / …续四」——续写标记
      「第二十七章：第二个孩子 / 续一」——其中一行只有续写标记
    这样「第2章 b」和「第2章 b2」仍会报重号，不至于把真重复漏掉。
    """
    a, b = (a or '').strip(), (b or '').strip()
    if not a or not b:
        return False
    if _CH_SUBNUM_RE.search(a) and _CH_SUBNUM_RE.search(b):
        return True
    if a == b:
        return False

    # 括号前主体相同、括号里的说明不同 → 同一章的不同小节
    ta, tb = _bracket_tail(a), _bracket_tail(b)
    if ta and tb and ta[0] == tb[0] and ta[1] != tb[1]:
        return True

    # 「第二十四章：我回来了 / 第二十四章：第二节」→ 同一章下的分节
    if _has_section_marker(a) or _has_section_marker(b):
        return True

    # 只差结尾的进度数字（倒计时28天 / 倒计时26-23天）→ 同一章的分段
    ka, kb = _numeric_tail_key(a), _numeric_tail_key(b)
    if ka == kb and ka != a.strip() and kb != b.strip() and len(ka) >= 5:
        return True

    # 续写标记：整行只有「续N」，或两行只差续写序号
    if _is_continue_only(a) or _is_continue_only(b):
        return True
    sa, sb = _continue_series(a), _continue_series(b)
    if sa and sb and sa[0] == sb[0] and sa[1] != sb[1]:
        return True

    if len(a) > len(b):
        a, b = b, a
    if b.startswith(a):
        tail = b[len(a):].strip(' 　:：、-—()（）【】[]·')
        return tail in _CH_SPLIT_MARKS or bool(_CH_CONT_RE.match(tail))
    if len(a) == len(b):
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        if len(diff) == 1 and diff[0][0] in _CH_SPLIT_MARKS and diff[0][1] in _CH_SPLIT_MARKS:
            return True
    return False


def cn_num_to_int(text):
    """「十二」「一百零三」「100」→ 整数，认不出返回 None。

    支持到万级（第九千九百九十九章也认），比 _sim_cn_to_int 的两位数范围宽，
    因为章节号经常上百上千。
    """
    t = (text or '').strip()
    if not t:
        return None
    if t.isdigit():
        try:
            return int(t)
        except ValueError:
            return None
    total = section = number = 0
    for ch in t:
        if ch in _CN_NUM_VAL:
            number = _CN_NUM_VAL[ch]
        elif ch in _CN_NUM_UNIT:
            if number == 0:
                number = 1        # 「十二」的十前面没数字，按 1 算
            section += number * _CN_NUM_UNIT[ch]
            number = 0
        elif ch == '万':
            section = (section + number) * 10000
            total += section
            section = number = 0
        else:
            return None
    return total + section + number


def detect_chapter_missing(content):
    """检测章节序号是否缺号（章节缺失）、重号、序号回退。

    按单位分组独立编号：「第1卷」和「第1章」互不干扰。
    下级标题再按上级标题划硬边界：二级（章/篇）用一级（卷/部/册/集）分段，
    三级（回/节）用一、二级分段。不同卷的「第N章」各自从 1 重新编号，
    跨卷比序号会把「第一卷末章 → 第四卷首章」误判成回退、假缺号。
    每段内部遇到序号变小（如分上/下部从头编号）才再切段，单独判连续性——
    不然「上部 1~30 章 + 下部 1~30 章」会被误报成 29 处重号。

    候选分两档（这是压误报的关键）：
      - 强候选：不含句子标点（，；。）的行，用来构建序号序列
      - 弱候选：含句子标点的行（「第09章：那次激情澎湃的调教……」这种标题，
        以及「第三章他推开门，屋里一片漆黑。」这种正文粘标题）
        弱候选不进序列，**只在正好能填上某个缺口时才认它是标题**——
        真标题被漏掉的情况因此不会误报缺号，正文里的引用也不会凭空插进序列。
      万一整本书的标题都带标点（强候选不足 2 个），退化成全部按强候选处理。

    返回：
      groups: [{unit, level, count, segments, gaps, dups, starts, restarts, weak_count}]
        gaps:   [{after, before, count, missing, line, after_line}]
                缺号；line = 后一个标题所在行，after_line = 前一个标题所在行
        dups:   [{num, lines}]                            重号
        starts: [{num, line}]                             段首不是第 1 章
        restarts: [{from_num, from_line, to_num, to_line}]  序号回退切段的两行
        weak_count: 有几处缺口被「带标点的标题」填平（提示用户少报了）
      gap_count / dup_count / restart_count / start_offset_count / weak_fill_count：汇总
      problem：是否真的有问题（有缺号或有重号）
    """
    buckets = {}
    level_lines = {}      # {层级: [标题行号]}，上级标题给下级标题划硬边界

    def _push(unit, num, lineno, text, weak):
        bucket = buckets.setdefault(unit, {'unit': unit,
                                           'level': _CH_UNIT_LEVEL.get(unit, 0),
                                           'items': []})
        bucket['items'].append((lineno, num, text, weak))

    for lineno, raw in enumerate(
            content.split('\n', _CH_MISSING_LINES_MAX)[:_CH_MISSING_LINES_MAX], 1):
        t = raw.strip()
        if not t or len(t) > _CH_NUM_LINE_MAX or not t.startswith('第'):
            continue
        weak = any(ch in t for ch in _CH_WEAK_PUNCT)

        # 「第0052章～第0053章·性起（三）」：一行覆盖多章。
        # 这种行只当弱候选（补缺口用），不进主序列——正文里「第一章到第五章的内容」
        # 这种句子长得一样，直接进序列会把号搅乱
        rm = _CH_NUM_RANGE_RE.match(t)
        if rm:
            a = cn_num_to_int(rm.group(1))
            b = cn_num_to_int(rm.group(2))
            if a and b and 0 < a <= b and (b - a) <= _CH_RANGE_SPAN_MAX:
                for n in range(a, b + 1):
                    _push(rm.group(3), n, lineno, t, True)
            continue

        matches = list(_CH_NUM_ANY_RE.finditer(t))
        if not matches or matches[0].start() != 0:
            continue
        # 括号里引用的章号不算本章编号（详见 _bracket_spans 注释）
        spans = _bracket_spans(t)
        if spans:
            matches = [m for m in matches
                       if not any(a < m.start() < b for a, b in spans)]
            if not matches:
                continue
        # 一行两个完整章号，两种可能：
        #   ① 「第52章 第53章」——合并章节，两个都数（_is_merged_chapter 认得出）
        #   ② 后面那个根本不是章号，是标题里的词：「第43章·第二回合」里的「第二回」，
        #      「第5章·第2回合」里的「第2回」。两段之间只隔分隔符（· ： 空格）时按第①种
        #      之外处理：只认第一个章号，不再整行丢弃（原来丢整行会误报缺号）
        #   ③ 「第三章讲的是第五章的事」——中间是实词，判为正文，整行跳过
        if len(matches) > 1 and not _is_merged_chapter(t, matches):
            first_level = _CH_UNIT_LEVEL.get(matches[0].group(2), 2)
            # 标题里混进别的层级单位：「第43章：…第一部完整档案」（部）、
            # 「第五十二章·师师之AV第二幕」（幕）。层级和章不同，不是第二个章号。
            if any(_CH_UNIT_LEVEL.get(x.group(2), 2) != first_level
                   for x in matches[1:]):
                matches = matches[:1]
            else:
                # 同层级才可能是「第三章讲的是第五章的事」：中间有实词就是正文
                between = t[matches[0].end():matches[1].start()]
                if not _CH_TITLE_SEP_RE.match(between):
                    continue
                matches = matches[:1]
        # 记下这行标题的层级：卷/部/册/集是一级，章/篇二级，回/节三级。
        # 下级标题的序号只在「同一上级标题之下」才连续（见下面分段逻辑）。
        first_level = _CH_UNIT_LEVEL.get(matches[0].group(2), 0)
        if first_level:
            level_lines.setdefault(first_level, []).append(lineno)

        for m in matches:
            num = cn_num_to_int(m.group(1))
            if num and num > 0:
                _push(m.group(2), num, lineno, t, weak)

    groups = []
    gap_count = dup_count = restart_count = start_offset_count = 0
    weak_fill_count = variant_count = 0

    for unit, bucket in buckets.items():
        items = bucket['items']
        if len(items) < 2:
            continue                      # 只出现一次的「第N章」判不出连续性

        strong = [it for it in items if not it[3]]
        if len(strong) < 2:
            # 标题普遍带标点的书：全当强候选，否则整本都检测不出来
            strong = items

        weak_lines = {}
        for it in items:
            if it[3]:
                weak_lines.setdefault(it[1], []).append(it[0])

        # 按上级标题划硬边界：不同卷/部的「第N章」各自从 1 重新编号，
        # 跨卷比序号只会得到一堆假回退和假缺号（2026-11-15 使用者指出）。
        # 二级标题用一级标题分段，三级标题用一、二级标题分段；
        # 没有上级标题时退回全书一个段（老行为）。
        level = bucket['level']
        bounds = []
        if level >= 2:
            for lv, ls in level_lines.items():
                if lv < level:
                    bounds.extend(ls)
            bounds.sort()
        if len(bounds) >= 2:
            scoped = {}
            for it in strong:
                scoped.setdefault(bisect_right(bounds, it[0]) - 1, []).append(it)
            scope_keys = sorted(scoped)
            scopes = [scoped[k] for k in scope_keys]
            # 只列真正含下级标题的那几段的边界，别把空卷的行号也报出来
            scope_lines = [bounds[k] for k in scope_keys
                           if 0 <= k < len(bounds)][:_CH_GAP_LIST_MAX]
        else:
            scopes = [strong]
            scope_lines = []
        scope_count = len(scopes)

        # 每段内部再按「序号严格变小」切段，这才是真回退；
        # 跨段（换卷）重新编号是正常写法，不计入 restarts。
        segments, restarts = [], []
        scope_restart_count = 0
        for scope in scopes:
            cur = []
            for item in scope:
                if cur and item[1] < cur[-1][1]:
                    segments.append(cur)
                    scope_restart_count += 1
                    # 记下回退发生在哪两行：以前只累计次数，页面给不出具体位置
                    if len(restarts) < _CH_GAP_LIST_MAX:
                        restarts.append({
                            'from_num': cur[-1][1], 'from_line': cur[-1][0],
                            'to_num': item[1], 'to_line': item[0],
                        })
                    cur = []
                cur.append(item)
            if cur:
                segments.append(cur)
        restart_count += scope_restart_count

        gaps, dups, starts, variants = [], [], [], []
        weak_filled = 0
        for seg in segments:
            if seg[0][1] != 1:
                # 段首不是第 1 章：若前面有过「第1章」的弱候选，说明首章只是带标点被跳过
                first_line = seg[0][0]
                if not any(L < first_line for L in weak_lines.get(1, [])):
                    starts.append({'num': seg[0][1], 'line': first_line})
                    start_offset_count += 1
            for i in range(1, len(seg)):
                prev_num, prev_line = seg[i - 1][1], seg[i - 1][0]
                num, line = seg[i][1], seg[i][0]
                if num == prev_num:
                    # 同号两行：只是「上/下」分节 → 只提示；否则算真重号
                    prev_text, cur_text = seg[i - 1][2].strip(), seg[i][2].strip()
                    if is_split_title(prev_text, cur_text):
                        if len(variants) < _CH_GAP_LIST_MAX:
                            variants.append({'num': num, 'lines': [prev_line, line],
                                             'texts': [prev_text[:40], cur_text[:40]]})
                            variant_count += 1
                    else:
                        dups.append({'num': num, 'lines': [prev_line, line],
                                     'text': cur_text[:40]})
                        dup_count += 1
                elif num > prev_num + 1:
                    if len(gaps) >= _CH_GAP_LIST_MAX:
                        continue
                    missing = []
                    for n in range(prev_num + 1, num):
                        if any(prev_line < L < line for L in weak_lines.get(n, [])):
                            weak_filled += 1        # 带标点的标题填上了这个号
                        else:
                            missing.append(n)
                    if not missing:
                        continue
                    gaps.append({
                        'after': prev_num,
                        'before': num,
                        'count': len(missing),
                        'missing': missing[:_CH_GAP_RANGE_MAX],
                        'line': line,
                        'after_line': prev_line,
                    })
                    gap_count += len(missing)
        weak_fill_count += weak_filled

        groups.append({
            'unit': unit,
            'level': bucket['level'],
            'count': len(strong),
            'segments': len(segments),
            'scopes': scope_count,
            'scope_lines': scope_lines,
            'restart_count': scope_restart_count,
            'first': strong[0][1],
            'last': strong[-1][1],
            'gaps': gaps,
            'dups': dups,
            'starts': starts,
            'restarts': restarts,
            'variants': variants,
            'weak_count': weak_filled,
            'ok': not gaps and not dups,
        })

    # 大单位在前（卷 > 章 > 节），同级按出现数量多的在前
    groups.sort(key=lambda g: (g['level'], -g['count']))

    parts = []
    if gap_count:
        parts.append(f'缺号 {gap_count} 章')
    if dup_count:
        parts.append(f'重号 {dup_count} 处')
    if restart_count:
        parts.append(f'序号回退 {restart_count} 处')

    return {
        'groups': groups,
        'gap_count': gap_count,
        'dup_count': dup_count,
        'restart_count': restart_count,
        'start_offset_count': start_offset_count,
        'weak_fill_count': weak_fill_count,
        'variant_count': variant_count,
        'problem': bool(gap_count or dup_count),
        'summary': '、'.join(parts),
    }


def is_separator_line(t):
    """纯符号装饰行（分隔线）"""
    return bool(_SEPARATOR_RE.match(_clean_line(t)))


def is_image_line(t):
    """整行是否只是一张图片：外链图片 / 本地图片路径 / [img:…] 表情标记"""
    t = _clean_line(t)
    if not t:
        return False
    # [img:…] 表情 / 图片标记
    if _IMG_MARK_RE.search(t):
        return True
    # 外链图片：「封面：https://…」「封面https://…」等带标签写法。
    # 只允许「封面/配图/插图/图片」这类图片标签做前缀——
    # 否则「链接：https://…」「作者博客：https://…」也会被误判成图片行。
    if re.match(r'^(?:封面图|封面|配图|插图|图片)?\s*[：:]?\s*(https?://\S+)$', t):
        return True
    # 本地图片路径：images/a.jpg、./图/01.png、D:\pics\a.jpg
    if re.match(r'^(?:[A-Za-z]:[\\/]|[./\\])?[^\s:*?"<>|]+\.'
                r'(?:jpe?g|png|gif|webp|bmp|svg)$', t, re.IGNORECASE):
        return True
    return False


# ==================== 作品指纹（work_id）====================
# 用于识别「同一本书换了文件名」，与文件名无关。
#
# 算法：MinHash 风格的「最小行哈希集合」
#   1. 正文按行归一化（去掉所有空白符），过滤掉过短的行（空行/纯序号）
#   2. 给每一行算一个固定的随机优先级（种子固定 → 跨进程/重启稳定）
#   3. 取优先级最小的 K 行，作为这本书的「指纹集合」
#   4. work_id = 指纹集合排序后整体哈希
#
# 注意：常量、盐值和算法**不要随意改动** ——
#       改了对已有缓存里的 work_id 就对不上，表现为重命名识别失效一次
#       （文件名匹配仍然有效，所以影响可控，重扫一次即可恢复）。
WORK_ID_VERSION = 2
WORK_ID_BYTES = 16              # 16 字节 = 32 位十六进制
WORK_ID_FINGERPRINT_LINES = 32  # 指纹集合大小（行数）
WORK_ID_SEED = 20240512         # 固定种子，保证跨进程稳定
WORK_ID_MIN_LINE_LEN = 6        # 太短的行（空行/序号）不参与计算
WORK_ID_MATCH_THRESHOLD = 0.5   # 相似度 >= 该值视为同一本书
WORK_ID_SALT = b'novel-work-id-v2'

# (realpath, size, mtime) -> work_id（进程内缓存，避免反复读全文）
_work_id_file_cache = OrderedDict()
MAX_WORK_ID_FILE_CACHE = 2000


def _normalize_fingerprint_line(line):
    """归一化一行文本，让空格/空白符差异不影响指纹"""
    if not line:
        return ''
    return re.sub(r'\s+', '', line)


def _fingerprint_line_hash(text):
    """单行文本 → 短哈希（指纹集合的元素）"""
    return hashlib.blake2b(text.encode('utf-8', errors='ignore'),
                           digest_size=8).hexdigest()


def _line_priority(text):
    """给一行文本算一个稳定的随机优先级（用于取「最小 K 行」）"""
    digest = hashlib.blake2b(text.encode('utf-8', errors='ignore'),
                             digest_size=16).digest()
    keyed = hashlib.blake2b(digest, key=WORK_ID_SALT, digest_size=8).digest()
    return int.from_bytes(keyed, 'big')


def extract_work_id_set(text):
    """从正文文本中抽取「指纹集合」（行哈希集合）；无有效行返回空集合"""
    if not text:
        return set()

    candidates = []
    for raw_line in text.splitlines():
        line = _normalize_fingerprint_line(raw_line)
        if len(line) >= WORK_ID_MIN_LINE_LEN:
            candidates.append(line)

    if not candidates:
        # 极短文本：退化为整篇哈希，至少保证「改名不变指纹」
        whole = _normalize_fingerprint_line(text)
        return {_fingerprint_line_hash(whole)} if whole else set()

    # 按固定优先级取最小的 K 行 —— 插入/追加不会改变已选中行的优先级
    candidates.sort(key=_line_priority)
    picked = candidates[:WORK_ID_FINGERPRINT_LINES]
    return {_fingerprint_line_hash(p) for p in picked}


def work_id_from_set(hashes):
    """指纹集合 → work_id 字符串"""
    if not hashes:
        return None
    joined = ''.join(sorted(hashes))
    return hashlib.blake2b(joined.encode('utf-8'),
                           key=WORK_ID_SALT,
                           digest_size=WORK_ID_BYTES).hexdigest()


def read_text_for_fingerprint(file_path, max_bytes=None):
    """读取正文用于计算指纹。

    max_bytes 为 None 时读取全文（建库时用）。
    """
    try:
        with open(file_path, 'rb') as f:
            head = f.read(3)
            f.seek(0)
            if head == b'\xef\xbb\xbf':
                raw = f.read()
                return raw[3:].decode('utf-8', errors='ignore')
            if head[:2] == b'\xff\xfe':
                raw = f.read()
                return raw[2:].decode('utf-16-le', errors='ignore')
            if head[:2] == b'\xfe\xff':
                raw = f.read()
                return raw[2:].decode('utf-16-be', errors='ignore')

            raw = f.read() if max_bytes is None else f.read(max_bytes)

        for enc in ('utf-8', 'gbk', 'gb18030', 'big5'):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode('utf-8', errors='ignore')
    except Exception as e:
        logger.warning(f"读取指纹内容失败 {file_path}: {e}")
        return ''


def read_and_decode_novel(file_path):
    """一次性读取并解码整本小说，返回 (raw_bytes, text, encoding)。

    扫描时 work_id 与详情解析都需要全文，过去各读一次；
    抽出公共实现让调用方读一次、两处复用。解码顺序与
    parse_novel_details 保持一致，保证两条路径结果相同。
    encoding 必须原样传给 parse_novel_details —— 它会进入行索引缓存，
    传哨兵值（如 'prefetched'）会让阅读页的增量解码器直接抛 LookupError。
    """
    with open(file_path, 'rb') as f:
        raw_data = f.read()

    if raw_data[:3] == b'\xef\xbb\xbf':
        return raw_data, raw_data[3:].decode('utf-8'), 'utf-8'
    if raw_data[:2] == b'\xff\xfe':
        return raw_data, raw_data[2:].decode('utf-16-le'), 'utf-16-le'
    if raw_data[:2] == b'\xfe\xff':
        return raw_data, raw_data[2:].decode('utf-16-be'), 'utf-16-be'

    for enc in ('utf-8', 'gbk', 'gb18030', 'big5'):
        try:
            return raw_data, raw_data.decode(enc), enc
        except UnicodeDecodeError:
            continue

    try:
        detected = chardet.detect(raw_data[:65536]).get('encoding') or 'utf-8'
    except Exception:
        detected = 'utf-8'
    return raw_data, raw_data.decode(detected, errors='ignore'), detected


def compute_work_id(file_path, _use_cache=True, text=None):
    """计算文件的 work_id（必须基于全文，不能用前缀近似）

    text：调用方若已读过并解码全文，可直接传入，避免同一文件被读第二遍
    （扫描时 work_id 与详情解析都需要全文，这是主要耗时）。
    """
    if not file_path or not os.path.isfile(file_path):
        return None

    try:
        stat = os.stat(file_path)
        cache_key = (os.path.realpath(file_path), stat.st_size, stat.st_mtime)
    except OSError:
        return None

    if _use_cache and cache_key in _work_id_file_cache:
        _work_id_file_cache.move_to_end(cache_key)
        return _work_id_file_cache[cache_key]

    if text is None:
        text = read_text_for_fingerprint(file_path)
    work_id = work_id_from_set(extract_work_id_set(text))

    if _use_cache:
        _work_id_file_cache[cache_key] = work_id
        while len(_work_id_file_cache) > MAX_WORK_ID_FILE_CACHE:
            _work_id_file_cache.popitem(last=False)

    return work_id


def extract_preview_clean(lines, max_lines=6, max_chars=300):
    """取正文开头作为预览。"""
    # 1. 跳过开头的元数据行；顺带收集封面/配图行，正文为空时兜底显示
    start = 0
    cover_lines = []
    for i in range(min(len(lines), 80)):
        t = _clean_line(lines[i])
        if not t:
            continue
        if is_image_line(t):
            cover_lines.append(t)
            start = i + 1
            continue
        if is_meta_line(t):
            start = i + 1
            continue
        if is_chapter_line_strict(t):
            start = i + 1  # 跳过章节标题本身
            break
        if len(t) > 3:
            start = i
            break

    # 2. 从 start 开始收集正文
    collected = []
    total_chars = 0

    for i in range(start, len(lines)):
        t = _clean_line(lines[i])

        if not t:
            if collected:
                break
            continue

        if is_meta_line(t):
            continue
        if is_separator_line(t):
            continue
        if len(t) <= 1:
            continue

        collected.append(t)
        total_chars += len(t)

        if len(collected) >= max_lines or total_chars >= max_chars:
            break

    if not collected:
        # 没有正文可预览，但有封面/配图 → 返回封面块（前端会渲染成 <img>）
        if cover_lines:
            return '\n'.join(cover_lines)
        return None

    preview = '\n'.join(collected)
    if len(preview) > max_chars:
        preview = preview[:max_chars].rstrip() + '……'

    return preview


# ==================== 简介提取函数 =====================
# 这些 txt 的结构很简单，简介就是「元数据结束 → 第一个章节标题」之间那一段。
# 所以这里不做任何「这是不是配图小标题」的猜测，只做三件事：
#   1. 定位简介段的起止
#   2. 认出其中的图片行（外链图片 / 本地图片 / [img:…] 表情），原样保留，
#      由前端 convertImageLinks() 渲染成 <img>
#   3. 其余行原样当文字保留
# 这样「作者配图」「摄影师配图」或任何别的写法，都只是简介里的一行普通文字，
# 不需要维护任何关键字表。
_INTRO_MARKERS = (
    '简介', '内容简介', '作品简介', '故事简介', '小说简介',
    '写在前面', '文案', '介绍', '故事介绍', '题记',
    '作者言', '作者语', '作者的话', '自序', '作者注', '作者按', '说明',
    '书籍简介', '本书简介', '文章简介',
)


# 简介段的字数上限：超过就整段判成正文（见 extract_intro_clean）。
# 体检项 check_intro_extraction 也引用它，两边口径才不会各写一个 3000。
_INTRO_MAX_CHARS = 3000


def _match_intro_marker(t):
    """返回 (是否是简介标记, 冒号后的内容)

    2026-12-02 容忍半角/全角空格插在词和冒号之间（如「简介 ：【FUNY图文】…」），
    之前严格前缀匹配导致这类简介定位失败、整段丢失成正文预览。
    """
    t = _clean_line(t)
    for m in _INTRO_MARKERS:
        mt = re.match(rf'^{re.escape(m)}\s*[：:]\s*(.*)$', t)
        if mt:
            return True, mt.group(1).strip()
    return False, ''


def extract_intro_clean(lines):
    """从正文行里提取简介；没有则返回 '无简介'"""
    if not lines:
        return '无简介'

    # ========== 1. 定位简介段 ==========
    # 起点：跳过开头的元数据行；有「简介：」则从它下一行开始。
    start = 0
    intro_marker_content = ''
    for i in range(min(len(lines), 50)):
        t = _clean_line(lines[i])
        if not t:
            continue
        is_marker, content = _match_intro_marker(t)
        if is_marker:
            intro_marker_content = content
            start = i + 1
            break
        if is_meta_line(t):
            start = i + 1
            continue
        # 章节标题或第一条普通正文 → 简介段从这里开始
        start = i
        break

    # 终点：第一个章节标题行（找不到就到文件末尾）
    end = len(lines)
    for i in range(start, len(lines)):
        if is_chapter_line_strict(_clean_line(lines[i])):
            end = i
            break

    # ========== 2. 逐行收集 ==========
    # 空行保留（用于分段），图片行保留（前端渲染成图片），其余文字原样保留。
    collected = []
    total_chars = 0

    for line in lines[start:end]:
        t = _clean_line(line)

        if not t:
            if collected:
                collected.append('')
            continue

        # 图片行：原样保留，交给前端渲染
        if is_image_line(t):
            collected.append(t)
            continue

        # 纯符号分隔行
        if is_separator_line(t):
            continue

        # 其他元数据行（书名/作者/链接等）不属于简介
        if is_meta_line(t):
            continue

        total_chars += len(t)
        if total_chars > _INTRO_MAX_CHARS:
            # 这一段太长，说明其实是正文而非简介
            return '无简介'

        collected.append(t)

    # 去掉首尾空行
    while collected and not collected[0]:
        collected.pop(0)
    while collected and not collected[-1]:
        collected.pop()

    intro = '\n'.join(collected).strip()

    # 「简介：内容」写在冒号后面的写法
    if intro_marker_content:
        intro = f"{intro_marker_content}\n{intro}".strip() if intro else intro_marker_content

    return intro if intro else '无简介'


# 与 extract_intro_clean / _META_PREFIXES 同义的图片行判定（本地图片、外链、
# [img:…] 标记）。「简介里只有图、没有文字」的书，提取结果里的文字只剩这些
# 标记 —— is_valid_intro 检查前必须先剔除，否则整段简介被判无效、丢成「无简介」。
_INTRO_IMAGE_LINE_RE = re.compile(
    r'^(?:'
    r'\[\s*img\s*[:：]?[^\]]*\]'                     # [img:01 caption=封面]
    r'|(?:封面图|封面|配图|插图|图片)?\s*[：:]?\s*https?://\S+'   # 封面：https://…
    r'|(?:[A-Za-z]:[\\/]|[./\\])?[^\s:*?"<>|]+\.(?:jpe?g|png|gif|webp|bmp|svg)'  # 本地路径
    r')$',
    re.IGNORECASE,
)


def intro_text_part(intro):
    """去掉简介里的图片行，只留文字部分（用于有效性校验）

    正文/阅读页会把图片行原样渲染成 <img>，所以图片行必须留在简介里；
    但它们不是文字，不能参与「过短 / 无标点」这类文字质量校验。
    """
    if not intro or intro == '无简介':
        return ''
    kept = [
        ln for ln in re.split(r'\r?\n', intro)
        if ln.strip() and not _INTRO_IMAGE_LINE_RE.match(_clean_line(ln))
    ]
    return '\n'.join(kept).strip()


def is_valid_intro(intro):
    """简介有效性校验：排除元数据误截、过短、无标点的内容

    ⚠️ 只看文字部分（intro_text_part）：以 [img:…] 开头的图文小说，正文全是
    「一句简述 + 多张配图」，旧逻辑拿标记行当文字算「无标点」，
    于是简介被判无效、详情页只剩预览，图片标记一并丢失。

    2026-12-02 两条放宽：
    1. 显式标记的简介直接信任——作者写了「简介：」「文案：」等标记的内容，
       不该再被「无标点」启发式毙掉（如「【FUNY图文】MIDA-749 口是心非的下属…九野ひなの」
       整句无标点，被降级成正文预览）。
    2. 【…】宣传标签算有效标点——推广式简介常是「【标签】剧名 演员」结构。
    """
    if not intro or intro == '无简介':
        return False
    if any(kw in intro for kw in ['书名：', '作者：', '标签：', '链接：']):
        return False
    text = intro_text_part(intro)
    if not text:
        # 纯图片简介（只有 [img:…] / 图片链接），没有正文可预览时也要能显示
        return True
    # 显式简介标记：作者亲口说的「这是简介」，信任
    if re.search(r'(^|\n)\s*(?:简介|内容简介|作品简介|文案|介绍|说明)\s*[：:]', text):
        return True
    # 2026-12-21 单句简介常只用省略号断句（「……妈妈是坏女人……对不起你……」），
    # 省略号也算标点，不能因为没有 ，。！？；：、 就降级成正文预览
    if len(text) > 10 and bool(re.search(r'[，。！？；：、…⋯]|【[^】]+】', text)):
        return True
    # 整段无任何标点的图文/推广式简介：够长仍当简介（书名/作者等元数据上面已拦过）
    return len(text) >= 20


def _intro_section_start(lines):
    """返回简介段起始行号（0-based）；与 extract_intro_clean 的起点判定保持一致。

    用于「全文阅读」虚拟章节定位：跳过文件头元数据，避免从书名/作者行开始读。
    """
    if not lines:
        return 0
    for i in range(min(len(lines), 50)):
        t = _clean_line(lines[i])
        if not t:
            continue
        is_marker, _ = _match_intro_marker(t)
        if is_marker:
            return i + 1
        if is_meta_line(t):
            continue
        return i
    return 0

# ==================== 快速解析文件头部获取元数据 =====================
def parse_file_content_fast(file_path):
    """快速解析TXT文件头部获取元数据（包含简介）"""
    current_hash = get_file_hash(file_path)
    if file_path in tag_parse_cache:
        cached_hash, cached_result = tag_parse_cache[file_path]
        if cached_hash == current_hash:
            return cached_result
    
    header = read_file_header(file_path, max_size=65536)
    
    if not header:
        result = {
            'title': '解析失败',
            'author': '未知作者',
            'site': '未知网站',
            'word_count': 0,
            'chapter_count': 1,
            'tags': '无',
            'publish_date': '未知',
            'file_path': file_path,
            'intro': '无简介'
        }
        tag_parse_cache[file_path] = (current_hash, result)
        return result
    
    lines = re.split(r'\r?\n|\r', header)
    
    title = strip_txt_ext(os.path.basename(file_path))
    author = "未知作者"
    site = "未知网站"
    link = ""
    publish_date = "未知"
    tags_from_meta = []
    
    meta_keywords = [
        '书名：', '作者：', '链接：', '标签：', '内容简介：', '说明：',
        # 封面/配图行也是元数据。漏了它，封面行会走 else 分支把元数据块判成结束
        # （含冒号 → meta_ended=True），写在它后面的「2026-01-02首发于：xxx」
        # 整行读不到，站点与日期全变成「未知」。与 Docker 版 510268a 同修。
        '封面：', '封面:', '封面图：', '封面图:', '配图：', '配图:',
        '插图：', '插图:', '图片：', '图片:',
        '首发于：', '首发于', '发布于：', '发布于', '发表于：', '发表于',
        '发布：', '发布', '首发：', '首发', '发表：', '转发：', '独发于', '转发于'
    ]
    
    found_meta = False
    meta_ended = False
    
    for line in lines[:30]:
        line = line.replace('\ufeff', '').strip()
        if not line:
            if found_meta:
                meta_ended = True
            continue
        
        if meta_ended:
            break
        
        is_meta_line = any(line.startswith(kw) for kw in meta_keywords)
        
        date_match = re.search(r'(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日]?)', line)
        publish_keywords = ['首发于', '发布于', '发表于', '发布', '首发', '发表', '转发', '独发']
        has_date_and_publish = date_match and any(kw in line for kw in publish_keywords)
        is_date_only = re.match(r'^\s*\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日]?\s*$', line)
        is_meta_line = is_meta_line or has_date_and_publish or is_date_only
        
        if line.startswith('链接：') or line.startswith('链接:'):
            found_meta = True
            link = line[3:].strip()
            if not link.startswith('http'):
                link_match = re.search(r'(https?://[^\s）\)>]+)', line)
                if link_match:
                    link = link_match.group(1)
            continue
        
        if line.startswith('标签：'):
            found_meta = True
            tag_raw = line[3:].strip()
            tags_list = re.split(r'[ /＃#，,、；;|、\s]+', tag_raw)
            tags_from_meta = [t.strip() for t in tags_list if t.strip()]
            continue
        
        if is_meta_line:
            found_meta = True
            
            if line.startswith('书名：') and title == strip_txt_ext(os.path.basename(file_path)):
                title = line[3:].strip()
            elif line.startswith('作者：'):
                author_raw = line[3:].strip()
                if '＆' in author_raw or '&' in author_raw or '、' in author_raw:
                    author_parts = re.split(r'[＆&、]', author_raw)
                    author_parts = [normalize_name(p.strip(), 'author') for p in author_parts if p.strip()]
                    author = ','.join(author_parts)
                else:
                    author = normalize_name(author_raw, 'author')
            else:
                publish_keywords = ['首发于：', '首发于', '发布于：', '发布于', '发表于：', '发表于', '发布：', '发布', '首发：', '首发', '发表：', '转发：', '独发于', '转发于']
                
                found_site = False
                for keyword in publish_keywords:
                    pos = line.find(keyword)
                    if pos != -1:
                        if site == '未知网站' and not found_site:
                            after_keyword = line[pos + len(keyword):].strip()
                            after_keyword = re.sub(r'^[：:：\s]*', '', after_keyword)
                            after_keyword = re.sub(r'[。，、；：\s]+$', '', after_keyword)
                            if after_keyword and len(after_keyword) < 30:
                                if not re.search(r'第[0-9零一二三四五六七八九十百千万]+[篇部章节回目]', after_keyword):
                                    site = normalize_name(after_keyword, 'site')
                                    found_site = True
                        
                        if publish_date == '未知':
                            date_match = re.search(r'(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})[日]?', line)
                            if date_match:
                                year, month, day = date_match.groups()
                                month = month.zfill(2)
                                day = day.zfill(2)
                                publish_date = f"{year}-{month}-{day}"
                        
                        if found_site and publish_date != '未知':
                            break
        else:
            if found_meta:
                line_clean = line.strip()
                if len(line_clean) < 10 and not re.search(r'[，。！？；：、]', line_clean):
                    continue
                if (LEVEL1_PATTERN.match(line_clean) or
                    LEVEL2_PATTERN.match(line_clean) or
                    is_level3(line_clean)):
                    continue
                if len(line_clean) > 15 or re.search(r'[，。！？；：、]', line_clean):
                    meta_ended = True
    
    file_size = os.path.getsize(file_path)
    estimated_words = file_size // 2

    chapter_titles = set()
    title_count = 0
    for line in lines[:500]:
        line_clean = line.strip()
        if not line_clean or len(line_clean) > 100:
            continue
        if (LEVEL1_PATTERN.match(line_clean) or
            LEVEL2_PATTERN.match(line_clean) or
            is_level3(line_clean)):
            chapter_titles.add(line_clean.lower())
            title_count += 1
            if title_count >= 200:
                break
    
    titles_text = ' '.join(chapter_titles)
    body_text_lower = header[:30000].lower()
    combined_text_lower = titles_text + ' ' + body_text_lower

    # 简介 / 预览：与 parse_novel_details 走同一套提取函数，避免两条路径给出不同结果
    intro = extract_intro_clean(lines)
    # 「简介」单独作为标签打分的信号源：以前和正文共用 header[:30000]，
    # 等于正文命中双计分，权重分层名存实亡。取不到简介就留空、不参与打分。
    intro_text = '' if intro in ('无简介', '') else intro.lower()

    tags_set = set()
    # 记录每个标签的来源，供 score_tags 计算权重
    tag_sources = {
        'meta': set(),
        'status': set(),
        'derived': set(),
        'filename': (os.path.basename(file_path) + ' ' + title).lower(),
        'chapter': titles_text,
        'intro': intro_text,
        'body': body_text_lower,
    }

    if tags_from_meta:
        for tag in tags_from_meta:
            tags_set.add(tag)
            tag_sources['meta'].add(tag)

    if CONFIG.get('auto_tag_enabled', True):
        # 信号分层打标（2026-12-17）：强信号命中即打，正文需过自适应门槛。
        # 详见 TAG_DENSITY_FACTOR 上方注释。
        strong_text = (tag_sources['filename'] + ' ' + tag_sources['chapter']
                       + ' ' + tag_sources['intro']).lower()
        body_len = len(body_text_lower)
        for original_keyword, keyword_lower in zip(TAG_KEYWORDS, TAG_KEYWORDS_LOWER):
            # ⚠️ 配图/视频/音频 是文件系统存在性标记，由下方 scan_media_types
            # 按配图目录实际内容生成，不能参与正文关键词匹配 ——
            # 小说里写到「视频」二字太常见，否则会把大量纯文字小说误标成「视频」。
            if keyword_lower in MEDIA_TAG_NAMES:
                continue
            if not keyword_lower:
                continue
            hit = False
            # 强信号：书名 / 章节标题 / 简介 —— 作者自己的表达，命中即打
            if keyword_lower in strong_text:
                hit = True
            else:
                # 弱信号：正文 —— 需达到自适应门槛（基准密度 × 系数）
                min_count, min_per_10k = _tag_body_gate(keyword_lower)
                hit = _tag_keyword_hits(body_text_lower, keyword_lower,
                                        min_count, min_per_10k, body_len)
            if hit:
                tags_set.add(normalize_tag(original_keyword))
    
    # ===== 在 parse_file_content_fast 中 =====

    filename = os.path.basename(file_path)
    if '完' in filename or '完结' in filename:
        tags_set.add('完结')
        tag_sources['status'].add('完结')

    # ===== 检测配图文件夹中的媒体文件（复用 get_image_folder_for_novel，支持 _images 和 _配图）=====
    media_folder = get_image_folder_for_novel(filename)

    if media_folder:
        # 递归扫描 + 统一扩展名，避免子目录遗漏与大小写/格式漂移
        media_types = scan_media_types(media_folder)

        if media_types['image']:
            tags_set.add('配图')
            tag_sources['status'].add('配图')
        if media_types['video']:
            tags_set.add('视频')
            tag_sources['status'].add('视频')
        if media_types['audio']:
            tags_set.add('音频')
            tag_sources['status'].add('音频')
        
    tags = list(tags_set)
    
    if tags:
        if CONFIG.get('enable_derived_tags', True):
            direct_hits = set(tags)
            derived = derive_tags(tags)
            # 记录哪些是推断出来的（不在直接命中集合里），权重会打折
            tag_sources['derived'] = {t for t in derived if t not in direct_hits}
            tags = derived
        tags = clean_tags(tags)
        # 按权重排序：最相关的排前面，首页/卡片只展示前 3 个（max_tags_display）。
        # 同时解决 set 顺序受哈希随机化影响、每次重启顺序都可能变的问题（2026-11-08）。
        tags = score_tags(tags, tag_sources)

    # 预览无条件提取：即使有简介也留一份正文开头，
    # 前端在卡片上展示时更丰富，且两边缓存字段才能对齐。
    preview = extract_preview_clean(lines)
    
    # 「封面：https://…」声明行：补封面工具写在「作者：」的下一行。
    # 这一行属于元数据、不进简介段，所以不能靠 intro/preview 去找，
    # 必须单独扫一遍文件头（与 Docker 版 parse_file_content_fast 同款）。
    # 正则内联：COVER_URL_RE 定义在本文件后半段，这里引用会 NameError。
    cover_url = ''
    for _line in lines[:200]:
        _t = _line.strip(' \t\r\n\u3000')
        if not _t.startswith('封面'):
            continue
        _m = re.search(r'https?://\S+', _t)
        if _m:
            cover_url = _m.group(0)
            break

    result = {
        'title': title[:50] + '...' if len(title) > 50 else title,
        'author': author,
        'site': site,
        'word_count': estimated_words,
        'chapter_count': 1,
        'tags': ','.join(tags) if tags else '无',
        'publish_date': publish_date,
        'link': link,
        'file_path': file_path,
        'intro': intro,
        'preview': preview,   # 🔥 新增
        'cover_url': cover_url
    }
    
    tag_parse_cache[file_path] = (current_hash, result)
    return result


# ================== 标签相关函数 ==================
def normalize_tag(tag):
    """把各种别名统一为主标签"""
    if not tag:
        return ''
    tag = str(tag).lower().strip()
    return TAG_ALIAS_TO_MAIN.get(tag, tag)

# ================== 清理和规范化标签 ==================
def clean_tags(tags_list):
    """清理和规范化标签"""
    if not tags_list:
        return []
    
    mapped = [normalize_tag(tag) for tag in tags_list if tag]
    
    seen = set()
    result = []
    for tag in mapped:
        tag = tag.strip()
        if tag and tag != '无' and len(tag) <= 12:
            if tag not in seen:
                seen.add(tag)
                result.append(tag)
    
    return result


def derive_tags(original_tags_list):
    """根据已有标签推导隐含的上级标签"""
    if not original_tags_list or not CONFIG.get('enable_derived_tags', True):
        return list(original_tags_list or [])

    result = set(original_tags_list)
    queue = list(result)
    while queue:
        tag = queue.pop()
        for implied_tag in TAG_IMPLICATIONS.get(tag, []):
            if implied_tag not in result:
                result.add(implied_tag)
                queue.append(implied_tag)

    return list(result)


# ===== 标签打标：信号分层 + 频次门槛（2026-12-17，两版一致）=====
#
# 起因：原逻辑是「正文里出现关键词就打标签」，出现一次也算。
# 后果是标签彻底失去区分度 —— 实测全库 5325 本：
#   「露出」正文命中率 90%，但书名/章节里只有 1%   （差 716 倍）
#   「高潮」82% vs 2%、「生活」78% vs 3%、「母」80% vs 14%
# 于是搜「出轨」命中 3208 本，标签栏挂 40+ 个几乎全中的标签。
#
# 新逻辑：标签由「作者自己表达的内容」决定，正文里的偶然提及不算。
#   强信号（命中即打，门槛为零）
#     · 书名/文件名   —— 作者给这本书的定位，最可信
#     · 章节标题     —— 作者写的目录，是内容概括
#     · 简介         —— 作者写的简介，是内容概括
#     · 显式「标签：」行 —— 作者亲手标的
#   弱信号（正文）
#     · 正文出现次数 ≥ TAG_BODY_MIN_COUNT
#     · 且密度 ≥ TAG_BODY_MIN_PER_10K 次/万字（防止长书蒙混过关）
#
# 效果（800 本抽样实测）：
#   平均每书标签数 46.7 → 18.5，覆盖率 >30% 的无区分度标签 45 → 13 个，
#   「出轨」正文命中 137 → 51，「绿帽」149 → 56。

# 正文命中的最低出现次数
TAG_BODY_MIN_COUNT = 3
# 正文命中的最低密度（次/万字）
TAG_BODY_MIN_PER_10K = 1.0
# 单字关键词（母/父）几乎没有信息量，正文门槛加倍
TAG_BODY_MIN_COUNT_SINGLE = 6
TAG_BODY_MIN_PER_10K_SINGLE = 2.0


def _tag_body_threshold(keyword):
    """正文打标的门槛：单字词门槛更高。"""
    if len(keyword) <= 1:
        return TAG_BODY_MIN_COUNT_SINGLE, TAG_BODY_MIN_PER_10K_SINGLE
    return TAG_BODY_MIN_COUNT, TAG_BODY_MIN_PER_10K


def _tag_keyword_hits(text_lower, keyword, min_count, min_per_10k, text_len):
    """关键词在文本里是否达到打标门槛。

    - 出现次数 ≥ min_count
    - 密度 ≥ min_per_10k 次/万字
    - 且不是每一处都被否定词修饰（「不是出轨」「没有出轨」不算命中）
    """
    if not keyword or not text_lower:
        return False
    count = text_lower.count(keyword)
    if count < min_count:
        return False
    if text_len:
        density = count / text_len * 10000
        if density < min_per_10k:
            return False
    return not _tag_negated_only(text_lower, keyword)


# ===== 标签打标：信号分层 + 自适应门槛（2026-12-17，两版一致）=====
#
# 起因：原逻辑是「正文里出现关键词就打标签」，出现一次也算。后果是标签
# 彻底失去区分度 —— 全库 5325 本实测：
#   「露出」正文命中率 90%，但书名/章节里只有 1%   （差 716 倍）
#   「高潮」82% vs 2%、「生活」78% vs 3%、「母」80% vs 14%
# 于是搜「出轨」命中 3208 本，每本书挂着 40+ 个几乎全中的标签。
#
# 新逻辑：标签由「作者自己表达的内容」决定，正文里的偶然提及不算。
#
#   强信号（命中即打，门槛为零）
#     · 书名/文件名 —— 作者给这本书的定位，最可信
#     · 章节标题   —— 作者写的目录，是内容概括
#     · 简介       —— 作者写的简介，是内容概括
#     · 显式「标签：」行 —— 作者亲手标的
#
#   弱信号（正文）—— 用「自适应门槛」判定
#     不同词的正常出现频率差几十倍（「露出」中位 5 次/3万字，
#     「偷窥」中位 1 次），统一阈值必然顾此失彼：
#       统一 ≥3 次 → 砍掉大量真题材标签（偷窥 182→43）
#       统一 ≥8 次 → 「露出」「高潮」这类泛词照样 30% 覆盖
#     正确做法：拿该词在全书库的「基准密度」做标尺，
#     本书密度 ≥ 基准 × 系数 → 算命中。
#     基准密度表（keyword_base_density）在 tag_rules.json 里，
#     一次性统计好随规则一起维护 —— 打标仍是单文件独立判定，
#     不破坏增量扫描（扫描按 mtime 跳过未改文件）。
#
# 效果（800 本抽样实测）：
#   平均每书标签数 47.4 → 18.6，覆盖率 >30% 的无区分度标签 45 → 9 个。

# 正文命中门槛：密度需达到该词基准密度的倍数
TAG_DENSITY_FACTOR = 1.5
# 正文命中门槛：绝对下限（次/万字），防止基准极低的词一次命中就打标
TAG_MIN_PER_10K = 1.5
# 正文命中门槛：最少出现次数
TAG_MIN_COUNT = 2
# 关键词基准密度表文件：自动统计的统计数据，随代码分发（不含用户信息）
TAG_BASE_DENSITY_FILE = os.path.join(DATA_DIR, 'tag_base_density.json')
# {关键词: 基准密度(次/万字)}
_TAG_BASE_DENSITY = {}


def load_tag_base_density(rules=None):
    """加载关键词基准密度表。

    优先读独立文件 data/tag_base_density.json（随仓库分发）；
    读不到再退回标签规则里的同名字段（兼容旧数据）。
    """
    global _TAG_BASE_DENSITY
    table = None
    try:
        if os.path.exists(TAG_BASE_DENSITY_FILE):
            table = load_json_file(TAG_BASE_DENSITY_FILE, {}) or {}
    except Exception:
        table = None
    if not table:
        table = (rules or {}).get('keyword_base_density') or {}
    _TAG_BASE_DENSITY = {}
    for kw, v in table.items():
        if isinstance(v, dict):
            d = v.get('base_density')
        else:
            d = v
        try:
            _TAG_BASE_DENSITY[str(kw).lower()] = float(d)
        except (TypeError, ValueError):
            continue
    return _TAG_BASE_DENSITY


def _tag_body_gate(keyword_lower):
    """正文打标门槛：(最少次数, 最低密度次/万字)。"""
    if not _TAG_BASE_DENSITY:
        # 惰性加载：规则刷新钩子在本模块定义之前就跑过，
        # 那时探针拿不到函数、基准表就没被载入，这里兜底重新读。
        load_tag_base_density(TAG_RULES)
    base = _TAG_BASE_DENSITY.get(keyword_lower)
    if base:
        return TAG_MIN_COUNT, max(TAG_MIN_PER_10K, base * TAG_DENSITY_FACTOR)
    # 没有基准数据（新加的关键词）→ 用保守的默认值
    return TAG_MIN_COUNT + 1, TAG_MIN_PER_10K


def _tag_keyword_hits(text_lower, keyword, min_count, min_per_10k, text_len):
    """关键词在文本里是否达到打标门槛。

    - 出现次数 ≥ min_count
    - 密度 ≥ min_per_10k 次/万字
    - 且不是每一处都被否定词修饰（「不是出轨」「没有出轨」不算命中）
    """
    if not keyword or not text_lower:
        return False
    count = text_lower.count(keyword)
    if count < min_count:
        return False
    if text_len:
        density = count / text_len * 10000
        if density < min_per_10k:
            return False
    return not _tag_negated_only(text_lower, keyword)


# ================== 否定上下文（打标签时用） ==================
# 「不是NTR」「没有出轨」会让关键词命中，但语义是反的，打标签就是错的。
# 只认"紧挨着关键词"的否定：前置串去掉空白后结尾是「不是/没有/并非…」
# 或单字 没/非/未/无/别。单字「不」刻意不收：「不同性格」里的「同性」会被误杀。
_TAG_NEG_PHRASES = ('不是', '没有', '并非', '不算', '不含', '不涉', '绝不是',
                    '杜绝', '拒绝', '无任何', '没有任何')
_TAG_NEG_CHARS = '没非未无别'


def _tag_negated_only(text, keyword):
    """关键词的每一处出现都紧跟在否定词后面 → True（不该打这个标签）。"""
    start = 0
    while True:
        pos = text.find(keyword, start)
        if pos < 0:
            return True
        prefix = text[max(0, pos - 8):pos].rstrip(' \t\u3000\r\n')
        if prefix.endswith(_TAG_NEG_PHRASES) or (prefix and prefix[-1] in _TAG_NEG_CHARS):
            start = pos + len(keyword)
            continue
        return False


# ================== 标签权重排序（与 Docker 版同一套） ==================
# 标签是「命中即打」的二元信号，一本书平均 40+ 个，首页只展示前 3 个，
# 不排序等于随机展示；而且 set 的顺序受哈希随机化影响，每次重启都可能变。
#   * 显式声明（「标签：」行）—— 作者亲自标的，最可信
#   * 文件名/书名 —— 对内容最强的概括
#   * 章节标题 —— 作者精选的概括
#   * 简介区 —— 内容摘要
#   * 正文头部 —— 可能只是偶然提及
TAG_WEIGHT_FILENAME = 6
TAG_WEIGHT_CHAPTER = 4
TAG_WEIGHT_INTRO = 2
TAG_WEIGHT_BODY = 1
TAG_DERIVED_FACTOR = 0.5


def score_tags(tags, sources):
    """给标签排序：置顶层（状态 / 显式声明）在前，其余按信号权重降序。"""
    if not tags:
        return []

    meta_tags = sources.get('meta') or set()
    status_tags = sources.get('status') or set()
    derived_tags = sources.get('derived') or set()
    filename_text = sources.get('filename') or ''
    chapter_text = sources.get('chapter') or ''
    intro_text = sources.get('intro') or ''
    body_text = sources.get('body') or ''

    pinned = []
    scored = []

    for tag in tags:
        if not tag:
            continue
        if tag in status_tags:
            pinned.append((0, tag))
            continue
        if tag in meta_tags:
            pinned.append((1, tag))
            continue

        tag_lower = tag.lower()
        score = 0.0
        score += min(filename_text.count(tag_lower), 3) * TAG_WEIGHT_FILENAME
        score += min(chapter_text.count(tag_lower), 5) * TAG_WEIGHT_CHAPTER
        score += min(intro_text.count(tag_lower), 5) * TAG_WEIGHT_INTRO
        score += min(body_text.count(tag_lower), 5) * TAG_WEIGHT_BODY

        if tag in derived_tags and score > 0:
            score *= TAG_DERIVED_FACTOR
        if score <= 0:
            score = 0.1

        scored.append((score, tag))

    pinned.sort(key=lambda x: (x[0], x[1]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [tag for _, tag in pinned] + [tag for _, tag in scored]


# ================== 检测文件编码（统一版本） ==================
def detect_encoding(file_path):
    """检测文件编码（统一版本）"""
    try:
        with open(file_path, 'rb') as f:
            raw_data = f.read(10000)
            
            if raw_data[:3] == b'\xef\xbb\xbf':
                return 'utf-8-sig'
            if raw_data[:2] == b'\xff\xfe':
                return 'utf-16-le'
            if raw_data[:2] == b'\xfe\xff':
                return 'utf-16-be'
            
            try:
                result = chardet.detect(raw_data)
                encoding = result.get('encoding', '')
                if encoding and encoding.lower() in ['gb2312', 'gbk', 'big5']:
                    return 'gbk'
                return encoding if encoding else 'utf-8'
            except Exception:
                return 'utf-8'
    except Exception:
        return 'utf-8'


def read_file_with_encoding(file_path):
    """使用检测到的编码读取文件"""
    encoding = detect_encoding(file_path)
    try:
        with open(file_path, 'r', encoding=encoding) as f:
            return f.read()
    except UnicodeDecodeError:
        for enc in ['utf-8', 'gbk', 'gb18030', 'big5', 'latin-1']:
            try:
                with open(file_path, 'r', encoding=enc) as f:
                    return f.read()
            except Exception:
                continue
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            return f.read()


# ==================== 空章节判定 =====================
# 有些小说文件为了排版会插入「只有标题、没有正文」的章节。
# 这类章节在目录里仍然要显示，但不应该可点击（点进去是空白页）。
# 判定方式：一个章节从它的标题行之后，到下一个章节标题行之前，
# 如果没有任何一行含实际正文（非空白、非分隔线一类的装饰行），
# 就认为它是空章节。
_EMPTY_CHAPTER_IGNORE_PATTERN = re.compile(
    r'^[\s\-—–~=*＊·•.。…_#※☆★✦✧]+$'
)


def _is_meaningful_body_line(line):
    """判断一行是否算「正文内容」（排除空行与分隔线装饰行）"""
    stripped = line.strip()
    if not stripped:
        return False
    if _EMPTY_CHAPTER_IGNORE_PATTERN.match(stripped):
        return False
    return True


# 章节级媒体标记：判定与阅读页 reader-core.js 的 localImage/Video/AudioPattern 对齐
# （都是 [类型:名称 ...]，类型支持中英文别名），保证「章节标了徽章」和「翻到这章真能看到媒体」一致。
_CHAPTER_MEDIA_PATTERNS = (
    ('i', re.compile(r'\[\s*(?:img|图|image)\s*[:：]\s*[^\s\]]+', re.IGNORECASE)),
    ('v', re.compile(r'\[\s*(?:video|vid|视频)\s*[:：]\s*[^\s\]]+', re.IGNORECASE)),
    ('a', re.compile(r'\[\s*(?:audio|aud|音乐|音频)\s*[:：]\s*[^\s\]]+', re.IGNORECASE)),
)


def chapter_media_flags(body_lines):
    """统计一章正文里出现哪些媒体：返回 'i'（配图）/ 'v'（视频）/ 'a'（音频）的组合串。"""
    found = set()
    for line in body_lines:
        if '[' not in line:
            continue
        for tag, pattern in _CHAPTER_MEDIA_PATTERNS:
            if tag not in found and pattern.search(line):
                found.add(tag)
        if len(found) == len(_CHAPTER_MEDIA_PATTERNS):
            break
    return ''.join(tag for tag, _ in _CHAPTER_MEDIA_PATTERNS if tag in found)


def annotate_chapter_media(all_chapters, lines):
    """就地给每个章节补 media 字段（i/v/a 组合串），供详情页章节名后的 emoji 徽章使用。"""
    total = len(lines)
    for idx, chapter in enumerate(all_chapters):
        try:
            start = int(chapter.get('line_number') or 1)
        except (TypeError, ValueError):
            start = 1
        if idx + 1 < len(all_chapters):
            try:
                end = int(all_chapters[idx + 1].get('line_number') or start) - 1
            except (TypeError, ValueError):
                end = total
        else:
            end = total
        chapter['media'] = chapter_media_flags(lines[start:max(start, end)])
    return all_chapters


def mark_empty_chapters(all_chapters, lines):
    """给每个章节打上 is_empty 标记，返回被标记为空的章节数

    传入的 all_chapters 必须已按 line_number 升序排列。
    """
    if not all_chapters:
        return 0

    total_lines = len(lines)
    empty_count = 0

    for idx, chapter in enumerate(all_chapters):
        start = chapter.get('line_number', 1)  # 1-based，指向标题行本身
        if idx + 1 < len(all_chapters):
            # 下一个章节的标题行不计入本章正文
            end = all_chapters[idx + 1].get('line_number', start) - 1
        else:
            end = total_lines

        # 只截取标题行之后的部分
        body = lines[start:max(start, end)] if end >= start else []

        has_body = any(_is_meaningful_body_line(line) for line in body)
        chapter['is_empty'] = not has_body
        if not has_body:
            empty_count += 1

    return empty_count


def parse_novel_details(file_path, prefetched=None):
    """解析小说详情：提取简介和三级章节结构（带缓存）

    prefetched：可选 (raw_bytes, text)。扫描流程里 compute_work_id 已读过全文，
    传入即可避免重复整本读取。
    """
    import time
    start = time.time()
    
    current_hash = get_file_hash(file_path)
    if prefetched is None and file_path in chapter_cache:
        cached_info = chapter_cache[file_path]
        if isinstance(cached_info, dict) and cached_info.get('file_hash') == current_hash:
            # hash 一致也再校验一次简介：旧版本写进去的坏简介（混入元数据、
            # 被截断成半行）不该继续复用，否则页面会一直显示错的简介。
            cached_intro = cached_info.get('intro', '') or ''
            if cached_intro and cached_intro != '无简介' and not is_valid_intro(cached_intro):
                print("🗑️ 缓存简介无效，重新解析")
                del chapter_cache[file_path]
            else:
                # 旧缓存可能没有 is_empty 标记（升级前生成的缓存），
                # 这种书必须重新解析补上空章节标记，否则详情页/阅读页
                # 跳过空白章节的功能不生效（直接命中旧缓存就被 return 了）。
                if any('is_empty' not in c for c in cached_info.get('all_chapters', [])):
                    print("🗑️ 缓存缺少空章节标记，重新解析")
                    del chapter_cache[file_path]
                else:
                    return cached_info
        else:
            if file_path in chapter_cache:
                del chapter_cache[file_path]
    
    image_info = get_novel_image_info(file_path)
    file_size = os.path.getsize(file_path)
    print(f"📖 开始解析: {os.path.basename(file_path)} ({file_size/1024/1024:.2f} MB)")
    
    t1 = time.time()
    pre_encoding = None
    if prefetched is not None:
        raw_data, _pre_text, pre_encoding = prefetched
        print(f"   ⏱️ 复用预读内容（跳过重复读取）")
    else:
        with open(file_path, 'rb') as f:
            raw_data = f.read()
    raw_for_index = raw_data
    print(f"   ⏱️ 读取文件: {time.time()-t1:.3f}s")
    
    t2 = time.time()
    content = None

    if prefetched is not None:
        # 预读路径：直接复用已解码文本，跳过编码探测。
        # 编码必须用预读时的真实值 —— 哨兵值一旦传进行索引缓存，
        # 阅读页 codecs.getincrementaldecoder('prefetched') 会抛 LookupError
        content = _pre_text
        encoding = pre_encoding or 'utf-8'
    elif raw_data[:3] == b'\xef\xbb\xbf':
        content = raw_data[3:].decode('utf-8')
        encoding = 'utf-8-sig'
    elif raw_data[:2] == b'\xff\xfe':
        content = raw_data[2:].decode('utf-16-le')
        encoding = 'utf-16-le'
    elif raw_data[:2] == b'\xfe\xff':
        content = raw_data[2:].decode('utf-16-be')
        encoding = 'utf-16-be'
    else:
        for enc in ['utf-8', 'gbk', 'gb18030', 'big5']:
            try:
                content = raw_data.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        
        if content is None:
            sample = raw_data[:65536]
            result = chardet.detect(sample)
            encoding = result['encoding'] or 'utf-8'
            content = raw_data.decode(encoding, errors='ignore')
    
    print(f"   ⏱️ 检测编码: {time.time()-t2:.3f}s, 编码={encoding}")
    
    if content.startswith('\ufeff'):
        content = content[1:]
    
    content = content.lstrip('\ufeff\u200b\u200c\u3000')
    set_line_index(file_path, current_hash, raw_for_index, encoding)
    lines = re.split(r'\r?\n|\r', content)
    
    # ========== 简介提取（统一走 extract_intro_clean）==========
    # 简介段起止由 extract_intro_clean 内部判定（元数据行跳过 → 首个章节标题截止），
    # 这里不再重复维护一套 meta_end_line / chapter_start_line 的边界推导。
    intro = extract_intro_clean(lines)
    intro_start_line = _intro_section_start(lines)

    # 没有简介时，提取正文开头作为预览
    # 预览无条件提取；intro 单独判定
    preview = extract_preview_clean(lines)
    if intro == '无简介':
        print(f"📝 无简介，提取预览: {len(preview) if preview else 0} 字")
    elif len(intro) > 50:
        print(f"📝 提取简介: {intro[:50]}...")
    else:
        print(f"📝 提取简介: {intro}")

    max_lines_to_scan = len(lines)
    chapters_level1 = []
    chapters_level2 = []
    chapters_level3 = []
    all_chapters = []
    
    for i, line in enumerate(lines[:max_lines_to_scan]):
        line_clean = line.strip()
        if not line_clean or len(line_clean) > 100:
            continue
        
        if LEVEL1_PATTERN.match(line_clean):
            chapter_info = {'text': line_clean, 'line_number': i + 1, 'level': 1}
            chapters_level1.append(chapter_info)
            all_chapters.append(chapter_info)
        elif LEVEL2_PATTERN.match(line_clean):
            chapter_info = {'text': line_clean, 'line_number': i + 1, 'level': 2}
            chapters_level2.append(chapter_info)
            all_chapters.append(chapter_info)
        elif is_level3(line_clean):
            chapter_info = {'text': line_clean, 'line_number': i + 1, 'level': 3}
            chapters_level3.append(chapter_info)
            all_chapters.append(chapter_info)
        
        if len(all_chapters) > 5000:
            print(f"⚠️ 已找到 {len(all_chapters)} 个章节，停止扫描")
            break
    
    print(f"📚 找到章节：一级 {len(chapters_level1)} 个，二级 {len(chapters_level2)} 个，三级 {len(chapters_level3)} 个")

    if not all_chapters:
        start_line = intro_start_line + 1
        virtual_chapter = {
            'text': '全文阅读',
            'line_number': start_line,
            'level': 1
        }
        all_chapters = [virtual_chapter]
        chapters_level1 = [virtual_chapter]
        print(f"📖 无章节结构，自动添加虚拟章节，从第 {start_line} 行开始")
    
    all_chapters = sorted(all_chapters, key=lambda x: x['line_number'])
    mark_empty_chapters(all_chapters, lines)
    annotate_chapter_media(all_chapters, lines)

    result = {
        'intro': intro if intro and intro != '无简介' else '无简介',
        'preview': preview, 
        'chapters_level1': chapters_level1,
        'chapters_level2': chapters_level2,
        'chapters_level3': chapters_level3,
        'all_chapters': all_chapters,
        'encoding': encoding,
        'has_images': image_info is not None,
        'image_folder': image_info['folder'] if image_info else None,
        'image_files': image_info['files'] if image_info else [],
        'line_count': len(lines),
        'file_hash': current_hash
    }
    
    chapter_cache[file_path] = result
    
    # 桌面版内存充裕，缓存上限放宽到 500 本（翻过的书基本都能秒开章节列表）；
    # Docker 版仍保持 200，那边要顾 NAS 的内存和缓存文件体积。
    CHAPTER_CACHE_MAX = 500
    if len(chapter_cache) > CHAPTER_CACHE_MAX:
        old_keys = list(chapter_cache.keys())[:50]
        for key in old_keys:
            del chapter_cache[key]
    
    return result


# 后台扫描函数
def scan_novel_files_background(full_scan=False):
    """后台扫描小说目录。

    修复点：
    - 扫描结果为空时也会正确清空 novel_data，不再残留已删除小说；
    - 全量扫描时解析章节详情，而不是只调用快速解析；
    - 异常时日志仍能打印正确的处理数量/耗时；
    - 应用 exclude_patterns / max_file_size_mb 配置。
    """
    global novel_data, scan_progress, chapter_cache, tag_parse_cache, image_cache

    # 首次扫描没有缓存时，即使调用方传 full_scan=False 也按全量扫描处理，
    # 否则只会调用快速解析，缺少章节详情。
    if not novel_data:
        full_scan = True

    start_time = time.time()
    files_to_scan = []
    scan_progress['start_time'] = start_time

    logger.info(f"开始扫描 - full_scan={full_scan}, 当前小说数={len(novel_data)}")

    if scan_progress['status'] == 'scanning':
        print("⚠️ 已有扫描任务进行中，跳过本次扫描")
        return

    try:
        scan_progress['status'] = 'scanning'
        scan_progress['current'] = 0
        scan_progress['phase'] = 'scan_dir'
        scan_progress['incremental'] = not full_scan
        scan_progress['message'] = '正在扫描目录...'

        if not os.path.exists(NOVEL_DIR):
            scan_progress['status'] = 'error'
            scan_progress['message'] = f'目录不存在：{NOVEL_DIR}'
            return

        # 记录「扫描进行中」标记：正常结束会清除，程序若在扫描途中退出，
        # 下次启动时 check_interrupted_scan() 就能发现上次没跑完
        try:
            save_scan_stats({
                'scan_in_progress': {
                    'type': 'full' if full_scan else 'incremental',
                    'start_time': start_time,
                }
            })
        except Exception as e:
            logger.warning(f"写入扫描进行中标记失败（不影响扫描）：{e}")

        exclude_patterns = [p for p in (CONFIG.get('exclude_patterns') or []) if p]
        try:
            max_size_bytes = int(CONFIG.get('max_file_size_mb', 100) or 0) * 1024 * 1024
        except (TypeError, ValueError):
            max_size_bytes = 0

        all_files = {}
        for filename in os.listdir(NOVEL_DIR):
            # 只认 .txt / .TXT 会漏掉 .Txt、.tXt 这类（2026-11-02 Docker 版就漏了一本 .Txt）
            if not filename.lower().endswith('.txt'):
                continue
            if any(pattern in filename for pattern in exclude_patterns):
                logger.info(f"跳过排除项: {filename}")
                continue

            file_path = os.path.join(NOVEL_DIR, filename)
            try:
                if max_size_bytes and os.path.getsize(file_path) > max_size_bytes:
                    logger.warning(f"跳过超大文件: {filename}")
                    continue
            except OSError as e:
                logger.warning(f"读取文件大小失败，跳过 {filename}: {e}")
                continue
            all_files[filename] = file_path

        scan_progress['total'] = len(all_files)

        changed_files_list = []
        image_changed_files = []
        new_files = []
        changed_files = []
        unchanged_files = []

        if not full_scan and novel_data:
            existing_files = {}
            for item in novel_data:
                filename = os.path.basename(item.get('file_path', ''))
                if filename:
                    existing_files[filename] = item

            _check_total = len(all_files)
            _checked = 0
            for filename, file_path in all_files.items():
                _checked += 1
                # 每 50 个文件刷新一次进度：这是增量扫描最耗时的环节
                if _checked % 50 == 0:
                    scan_progress['current'] = _checked
                    scan_progress['total'] = _check_total
                    scan_progress['message'] = f'正在检查书目：{_checked}/{_check_total}'
                try:
                    current_mtime = os.path.getmtime(file_path)
                except OSError:
                    continue

                if filename in existing_files:
                    old_item = existing_files[filename]
                    old_mtime = old_item.get('mtime')

                    if old_mtime == current_mtime:
                        new_image_folder = get_image_folder_for_novel(filename)
                        new_has_images = new_image_folder is not None

                        # 老缓存可能没有 work_id（本功能加入前生成的），
                        # 增量扫描时补算一次，避免一直缺失。
                        if not old_item.get('work_id'):
                            try:
                                old_item['work_id'] = compute_work_id(file_path)
                            except Exception as e:
                                logger.warning(f"补算 work_id 失败 {filename}: {e}")

                        # 🔥 未变化的文件也要刷新媒体标签。
                        # 「配图/视频/音频」原本只在 parse_file_content_fast
                        # 里生成，而未变化文件不会重跑该函数 —— 于是后往配图
                        # 目录里加的图/视频，标签永远停在首次扫描那一刻。
                        # 这里单独重算，成本仅一次目录遍历，远低于重解析整本。
                        if new_image_folder:
                            _refresh_media_tags(old_item, new_image_folder)
                        else:
                            _strip_media_tags(old_item)

                        if new_has_images != old_item.get('has_images', False) or new_image_folder != old_item.get('image_folder'):
                            print(f"🖼️ 配图变化: {filename}")
                            image_changed_files.append(filename)
                            old_item['has_images'] = new_has_images
                            old_item['image_folder'] = new_image_folder
                            base_name = strip_txt_ext(filename)
                            image_cache.pop(base_name, None)
                            unchanged_files.append(old_item)
                        else:
                            old_item['file_path'] = file_path
                            unchanged_files.append(old_item)
                    else:
                        changed_files.append(filename)
                        changed_files_list.append(filename)
                        chapter_cache.pop(file_path, None)
                        tag_parse_cache.pop(file_path, None)
                        base_name = strip_txt_ext(filename)
                        image_cache.pop(base_name, None)
                else:
                    new_files.append(filename)

            files_to_scan = new_files + changed_files
            # 检查阶段收尾，切到解析阶段（百分比由接口按阶段加权）
            scan_progress['phase'] = 'parse'
            scan_progress['current'] = 0
            scan_progress['total'] = len(files_to_scan)

            message_parts = []
            if new_files:
                message_parts.append(f"{len(new_files)} 个新增")
            if changed_files:
                message_parts.append(f"{len(changed_files)} 个修改")
            if image_changed_files:
                message_parts.append(f"{len(image_changed_files)} 个配图变化")

            scan_progress['message'] = (
                f"发现 {', '.join(message_parts)}，将扫描 {len(files_to_scan)} 个文件"
                if message_parts else "没有文件变化"
            )
            temp_data = unchanged_files.copy()
        else:
            chapter_cache.clear()
            tag_parse_cache.clear()
            image_cache.clear()
            print("✅ 全量扫描：已清空所有缓存")

            files_to_scan = list(all_files.keys())
            temp_data = []
            # 全量扫描没有「检查书目」阶段，直接进入解析（百分比 0-100）
            scan_progress['phase'] = 'parse'
            scan_progress['current'] = 0
            scan_progress['total'] = len(files_to_scan)
            scan_progress['message'] = f'完全扫描 {len(files_to_scan)} 个文件...'

        files_needing_details = set(all_files.keys()) if full_scan else (set(new_files) | set(changed_files_list))
        batch_size = 50
        for batch_start in range(0, len(files_to_scan), batch_size):
            batch = files_to_scan[batch_start:batch_start + batch_size]

            for filename in batch:
                scan_progress['current'] += 1
                scan_progress['message'] = f'正在解析：{filename[:30]}...'
                file_path = all_files[filename]

                if not is_file_readable(file_path):
                    logger.warning(f"文件不可读，跳过: {filename}")
                    continue

                try:
                    base_info = {
                        'filename': filename,
                        'progress': parse_progress(filename),
                        'file_size': os.path.getsize(file_path) // 1024,
                        'file_hash': get_file_hash(file_path),
                        'mtime': os.path.getmtime(file_path),
                        'file_path': file_path
                    }
                except OSError as e:
                    logger.warning(f"读取文件信息失败，跳过 {filename}: {e}")
                    continue

                # 🔥 性能：整本只读一次。
                # work_id 需要全文，详情解析也需要全文，过去各读一次。
                # 这里先读一次，解码结果同时喂给两者；
                # 只在「需要算 work_id」或「详情未命中缓存」时才读盘。
                _need_details = filename in files_needing_details
                _details_cached = (not _need_details) or (
                    file_path in chapter_cache
                    and isinstance(chapter_cache.get(file_path), dict)
                    and chapter_cache[file_path].get('file_hash') == get_file_hash(file_path)
                )
                prefetched = None
                _cached_wid = None
                try:
                    _st = os.stat(file_path)
                    _ck = (os.path.realpath(file_path), _st.st_size, _st.st_mtime)
                    _cached_wid = _work_id_file_cache.get(_ck)
                except OSError:
                    pass

                if _cached_wid is None or not _details_cached:
                    try:
                        prefetched = read_and_decode_novel(file_path)
                    except Exception as e:
                        logger.warning(f"读取正文失败 {filename}: {e}")

                # work_id：「作品指纹」，与文件名无关。
                # 缓存里存一份，重启加载时不必为了它重读全文。
                try:
                    base_info['work_id'] = compute_work_id(
                        file_path,
                        text=(prefetched[1] if prefetched else None))
                except Exception as e:
                    logger.warning(f"计算 work_id 失败 {filename}: {e}")
                    base_info['work_id'] = None

                try:
                    content_info = parse_file_content_fast(file_path) or {}
                except Exception as e:
                    logger.warning(f"快速解析失败，跳过 {filename}: {e}")
                    continue

                if _need_details:
                    try:
                        detail_info = parse_novel_details(file_path, prefetched=prefetched)
                        if detail_info.get('intro') and detail_info.get('intro') != '无简介':
                            content_info['intro'] = detail_info['intro']
                        if detail_info.get('all_chapters'):
                            content_info['chapter_count'] = len(detail_info['all_chapters'])
                    except Exception as e:
                        logger.warning(f"解析章节详情失败 {filename}: {e}")

                if 'intro' not in content_info:
                    content_info['intro'] = '无简介'

                novel_info = {**base_info, **content_info}

                # 🔥 修复：全量/重新解析的条目必须补上配图目录字段。
                # 过去只有「未变化」与「改名」分支会写 has_images/image_folder，
                # 走解析分支的条目（含全量扫描的全部书）这两个字段一直缺失
                # （has_images=False, image_folder=None），导致详情页拿不到配图，
                # 即使 _images 目录确实存在。
                _img_folder = get_image_folder_for_novel(filename)
                novel_info['has_images'] = _img_folder is not None
                novel_info['image_folder'] = _img_folder

                temp_data.append(novel_info)

            # 改为让出 CPU（sleep(0)）而不是固定等 50ms：
            # 5000 本书按批累积下来会白等好几分钟，而真正瓶颈是磁盘 I/O。
            time.sleep(0)

        temp_data.sort(key=lambda x: (x.get('filename') or '').lower())
        novel_data = temp_data.copy()
        save_cache()

        if not full_scan:
            message_parts = []
            if new_files:
                message_parts.append(f"新增 {len(new_files)} 本")
            if changed_files:
                message_parts.append(f"更新 {len(changed_files)} 本")
            if image_changed_files:
                message_parts.append(f"刷新 {len(image_changed_files)} 本配图")

            scan_progress['message'] = (
                f"扫描完成！{', '.join(message_parts)}" if message_parts
                else "扫描完成，没有变化"
            )
        else:
            scan_progress['message'] = f'全量扫描完成！共 {len(novel_data)} 本小说'

        # 持久化本次扫描统计，供首页「扫描管理」区块展示「上次扫描」信息
        try:
            duration = time.time() - start_time
            scan_stats = {
                'last_scan_time': time.time(),
                'last_scan_type': 'full' if full_scan else 'incremental',
                'last_scan_total': len(novel_data),
                'last_scan_new': len(new_files) if not full_scan else 0,
                'last_scan_updated': len(changed_files) if not full_scan else 0,
                'last_scan_images': len(image_changed_files) if not full_scan else 0,
                'last_scan_duration': round(duration, 1),
                # 本次正常结束：清掉进行中标记
                'scan_in_progress': None,
            }
            # 中断告警的清除要保守：启动后很快就会自动跑一次增量扫描，
            # 若无条件清除，用户还没打开页面告警就没了。
            # 规则：全量成功 → 清除任何告警；增量成功 → 只清除「增量被中断」的告警。
            prev = load_scan_stats()
            pending = prev.get('last_scan_interrupted') if isinstance(prev, dict) else None
            keep_warn = bool(pending) and not full_scan and pending.get('type') == 'full'
            scan_stats['last_scan_interrupted'] = pending if keep_warn else None
            # 全量扫描成功才更新，增量扫描不碰它（merge 写入会保留旧值）
            if full_scan:
                scan_stats['last_full_scan_time'] = scan_stats['last_scan_time']
            save_scan_stats(scan_stats)
        except Exception as e:
            print(f"⚠️ 保存扫描统计失败：{e}")

        scan_progress['status'] = 'completed'
        cache['filter_options'] = None
        cache['data_hash'] = None
        print(f"✅ 扫描完成，共 {len(novel_data)} 本小说")

    except Exception as e:
        scan_progress['status'] = 'error'
        scan_progress['message'] = f'扫描出错：{str(e)}'
        print(f"❌ 扫描失败：{e}")
        traceback.print_exc()
        # 扫描出错：清掉进行中标记，并留下可展示的中断原因
        try:
            save_scan_stats({
                'scan_in_progress': None,
                'last_scan_interrupted': {
                    'type': 'full' if full_scan else 'incremental',
                    'start_time': start_time,
                    'reason': f'扫描出错：{e}',
                },
            })
        except Exception:
            pass
    finally:
        # 兜底：任何未预期路径都不要留下「进行中」标记，否则下次启动会误报
        if scan_progress.get('status') != 'completed':
            try:
                save_scan_stats({'scan_in_progress': None})
            except Exception:
                pass
        elapsed = time.time() - start_time
        logger.info(
            f"扫描结束 - 处理文件: {len(files_to_scan)}, "
            f"最终小说数: {len(novel_data)}, "
            f"耗时: {elapsed:.1f}s"
        )


# ===================== 路由 =====================
@app.route('/api/scan_progress')
def get_scan_progress():
    if scan_progress['status'] == 'scanning':
        # 分阶段加权：增量的「检查书目」占 0-55%，「解析」占 55-100%；
        # 全量扫描没有检查阶段，直接 0-100%。这样 total 切换时百分比不会倒退。
        _cur = scan_progress['current']
        _tot = scan_progress['total']
        if scan_progress.get('phase') == 'scan_dir':
            percentage = int(_cur / _tot * 55) if _tot else 0
        elif scan_progress.get('incremental'):
            percentage = 55 + int(_cur / _tot * 45) if _tot else 55
        else:
            percentage = int(_cur / _tot * 100) if _tot else 0
        elapsed = time.time() - scan_progress['start_time'] if scan_progress['start_time'] else 0
        
        if scan_progress['current'] > 0:
            speed = scan_progress['current'] / elapsed if elapsed > 0 else 0
            remaining = (scan_progress['total'] - scan_progress['current']) / speed if speed > 0 else 0
        else:
            remaining = 0
        
        return jsonify({
            'status': scan_progress['status'],
            'current': scan_progress['current'],
            'total': scan_progress['total'],
            'percentage': percentage,
            'message': scan_progress['message'],
            'elapsed': int(elapsed),
            'remaining': int(remaining)
        })
    else:
        return jsonify({
            'status': scan_progress['status'],
            'message': scan_progress['message'],
            'total': scan_progress['total'],
            'current': scan_progress['current']
        })


@app.route('/api/start_scan', methods=['POST'])
def start_scan():
    full = request.args.get('full', 'false').lower() == 'true'
    if scan_progress['status'] != 'scanning':
        thread = threading.Thread(target=scan_novel_files_background, args=(full,))
        thread.daemon = True
        thread.start()
        return jsonify({'status': 'started', 'full_scan': full})
    return jsonify({'status': 'already_scanning'})


# ===== 搜索：分层过滤 + 相关度排序（2026-12-17，两版一致）=====
#
# 起因：原搜索把 title/author/tags/site/intro 平铺 OR 起来，
# 而标签是从正文自动派生的（「出轨」这类词正文里出现一次就打标），
# 于是搜「出轨」命中 3208 本、133 页，根本没法定位目标书。
#
# 改成两件事（借鉴线上小说站的标准做法）：
#   1. 结果集收敛：书名/作者命中优先，只有这两个字段一个都没命中时，
#      才放宽到 标签/站点/简介 —— 保证「搜标签词」仍然搜得到。
#   2. 结果排序：按相关度打分，命中字段优先级 高 → 低。
#      标签还额外按「区分度」打折：覆盖率 90% 的标签（人妻/露出/大胸…）
#      几乎不给分，覆盖率 1% 的长尾标签给高分。
#
# 效果（全库 5317 本实测）：
#   出轨 3208→63（2%）  绿帽 2670→119（4%）  人妻 4518→142（3%）  母 4480→598（13%）

# 各字段的命中权重：书名最高，简介最低
_SEARCH_W_TITLE_HEAD = 1000   # 书名开头命中
_SEARCH_W_TITLE = 800        # 书名包含
_SEARCH_W_TITLE_EQ = 500     # 书名完全等于
_SEARCH_W_AUTHOR_HEAD = 700  # 作者开头命中
_SEARCH_W_AUTHOR = 600       # 作者包含
_SEARCH_W_SITE = 300         # 站点
_SEARCH_W_INTRO = 50         # 简介（最低）
_SEARCH_W_TAG_MAX = 60       # 标签最高分（长尾标签才有）
# 标签流行度缓存：{标签: 出现次数}，用来算区分度
_search_tag_freq_cache = {}


def _search_tag_freq(novels):
    """统计每个标签出现多少本书（用于给标签打折）。"""
    global _search_tag_freq_cache
    freq = {}
    for n in novels:
        raw = n.get('tags') or ''
        if not raw or raw == '无':
            continue
        for t in raw.split(','):
            t = t.strip()
            if t:
                freq[t] = freq.get(t, 0) + 1
    _search_tag_freq_cache = freq
    return freq


def _search_tag_score(tag, freq, total):
    """标签命中的得分：覆盖率越高越不值钱（长尾标签才是强信号）。"""
    cov = freq.get(tag, 0) / total if total else 1.0
    return max(1, int(_SEARCH_W_TAG_MAX * (1 - cov) ** 2))


def search_novels(novels, keyword, intro_min_len=2):
    """按关键词搜索：先分层收敛结果集，再按相关度排序。

    返回 (结果列表, 模式)。模式 'core' = 书名/作者有命中（已收敛），
    'broad' = 书名作者全无、放宽到标签/站点/简介。
    """
    if not keyword:
        return list(novels), 'core'
    needle = keyword.lower()
    total = len(novels) or 1
    freq = _search_tag_freq(novels)

    # ---- 第一层：书名 / 作者（强信号）----
    core = []
    for n in novels:
        if (needle in str(n.get('title', '')).lower()
                or needle in str(n.get('author', '')).lower()):
            core.append(n)

    if core:
        pool, mode = core, 'core'
    else:
        # ---- 第二层：标签 / 站点 / 简介（书名作者全无才放宽）----
        # 简介只在搜索词 ≥2 字时参与：单字（「母」）在几十万字简介里
        # 会命中一大片，既慢又没有指向性。
        use_intro = len(keyword) >= intro_min_len
        pool, mode = [], 'broad'
        for n in novels:
            if (needle in str(n.get('tags', '')).lower()
                    or needle in str(n.get('site', '')).lower()
                    or (use_intro and needle in str(n.get('intro', '')).lower())):
                pool.append(n)

    # ---- 相关度打分 ----
    scored = []
    for n in pool:
        s = 0
        title = str(n.get('title', '')).lower()
        author = str(n.get('author', '')).lower()
        if needle in title:
            s += _SEARCH_W_TITLE_HEAD if title.startswith(needle) else _SEARCH_W_TITLE
            if title == needle:
                s += _SEARCH_W_TITLE_EQ
        if needle in author:
            s += _SEARCH_W_AUTHOR_HEAD if author.startswith(needle) else _SEARCH_W_AUTHOR
        raw_tags = str(n.get('tags') or '')
        if raw_tags and raw_tags != '无':
            for t in raw_tags.split(','):
                t = t.strip()
                if t and needle in t.lower():
                    s += _search_tag_score(t, freq, total)
                    break
        if needle in str(n.get('site', '')).lower():
            s += _SEARCH_W_SITE
        if needle in str(n.get('intro', '')).lower():
            s += _SEARCH_W_INTRO
        if s > 0:
            scored.append((s, n))

    # 分数高的在前；同分按书名排，保证结果稳定
    scored.sort(key=lambda x: (-x[0], str(x[1].get('title', '')).lower()))
    return [n for _, n in scored], mode


def get_filter_options_cached():
    """获取所有筛选选项（带缓存）"""
    global novel_data, cache
    
    current_hash = get_data_hash(novel_data)
    
    if cache['filter_options'] and cache['data_hash'] == current_hash:
        return cache['filter_options']
    
    if not novel_data:
        result = [], [], []
    else:
        author_count = {}
        for n in novel_data:
            if n.get('author', '未知作者') != '未知作者':
                author = n.get('author')
                author_count[author] = author_count.get(author, 0) + 1
        authors = sorted(author_count.keys(), key=lambda x: (-author_count[x], x))
        
        site_count = {}
        for n in novel_data:
            if n.get('site', '未知网站') != '未知网站':
                site = n.get('site')
                site_count[site] = site_count.get(site, 0) + 1
        sites = sorted(site_count.keys(), key=lambda x: (-site_count[x], x))
        
        tag_count = {}
        for n in novel_data:
            tags_value = n.get('tags') or ''
            if tags_value and tags_value != '无':
                for tag in tags_value.split(','):
                    if tag:
                        tag_count[tag] = tag_count.get(tag, 0) + 1
        tags = sorted(tag_count.keys(), key=lambda x: (-tag_count[x], x))
        
        result = authors, tags, sites
    
    cache['filter_options'] = result
    cache['data_hash'] = current_hash
    cache['last_update'] = time.time()
    
    return result


@app.route('/api/search/suggest')
def api_search_suggest():
    q = (request.args.get('q') or '').strip().lower()
    limit = request.args.get('limit', 10, type=int)
    limit = max(1, min(limit or 10, 50))
    if not q:
        return jsonify({'suggestions': []})

    values = []
    seen = set()
    for novel in novel_data:
        candidates = [
            novel.get('title', ''),
            novel.get('author', ''),
            novel.get('site', ''),
        ]
        tags = str(novel.get('tags') or '')
        if tags and tags != '无':
            candidates.extend(t.strip() for t in tags.split(',') if t.strip())

        for value in candidates:
            value = str(value or '').strip()
            if not value or value in seen:
                continue
            if q in value.lower():
                seen.add(value)
                values.append(value)

    values.sort(key=lambda x: (not x.lower().startswith(q), x.lower()))
    return jsonify({'suggestions': values[:limit]})


@app.route('/api/search/stats')
def api_search_stats():
    size = os.path.getsize(CACHE_FILE) if os.path.exists(CACHE_FILE) else 0
    return jsonify({
        'doc_count': len(novel_data),
        'index_dir': NOVEL_DIR,
        'index_size_mb': round(size / 1024 / 1024, 2)
    })


@app.route('/api/search/rebuild', methods=['POST'])
def api_search_rebuild():
    if scan_progress['status'] != 'scanning':
        thread = threading.Thread(target=scan_novel_files_background, args=(True,), daemon=True)
        thread.start()
    return jsonify({'success': True, 'count': len(novel_data), 'message': '已开始后台重建'})


@app.route('/open_file_ajax/<path:file_path>', methods=['POST'])
def open_file_ajax(file_path):
    try:
        import urllib.parse
        file_path = urllib.parse.unquote(file_path)
        print(f"📂 原始路径: {file_path}")
        
        filename = safe_basename(file_path)
        if os.path.isfile(file_path) and is_path_within(NOVEL_DIR, file_path):
            final_path = os.path.realpath(file_path)
        else:
            try:
                final_path = safe_join(NOVEL_DIR, filename)
            except ValueError:
                return jsonify({'success': False, 'error': '路径不合法'})

            if not os.path.exists(final_path):
                for root, dirs, files in os.walk(NOVEL_DIR):
                    if filename in files:
                        candidate = os.path.join(root, filename)
                        if is_path_within(NOVEL_DIR, candidate):
                            final_path = candidate
                        break
        print(f"📂 最终路径: {final_path}")
        
        if not os.path.exists(final_path):
            return jsonify({'success': False, 'error': f'文件不存在: {final_path}'})
        
        editor_path = CONFIG.get('editor_path', '')
        if not editor_path:
            return jsonify({'success': False, 'error': '未配置外部编辑器路径，请在设置里填写 editor_path'})

        # 「打开并标出全部问题」：额外拼 EmEditor 的 /mf 只读高亮宏。
        # 不传 highlight 时行为与原来完全一致，仍是 [编辑器, 路径]。
        payload = request.get_json(silent=True) or {}
        args = [editor_path, final_path]
        if payload.get('highlight'):
            if 'emeditor' not in os.path.basename(editor_path).lower():
                return jsonify({'success': False, 'error': '标出问题需要 EmEditor，请在设置里把文本编辑器改成 EmEditor'})
            macro_path = os.path.join(BASE_DIR, 'emeditor_highlight.jsee')
            if not os.path.isfile(macro_path):
                return jsonify({'success': False, 'error': f'高亮宏不存在: {macro_path}'})

            # 以书架自己的栈配对结果为准，把行号内嵌进一份临时宏再交给 /mf。
            # 不让宏另跑一套正则自猜，否则网页报括号问题、编辑器却定位到引号问题上。
            # 全量扫描结果不带 brackets 明细，所以这里按单文件只重跑这一项。
            try:
                scan = check_txt_health(final_path, checks=['brackets'])
                found = set()
                for _pair, st in (scan.get('brackets') or {}).items():
                    found.update(st.get('unclosed_lines') or [])
                    found.update(st.get('extra_close_lines') or [])
                lines = sorted(found)
            except Exception as e:
                print(f"⚠️ 体检重跑失败，退回纯高亮: {e}")
                lines = []

            with open(macro_path, 'r', encoding='utf-8') as f:
                macro_src = f.read()
            # 匹配整行而不是只匹配占位串：注释里也提到过占位串，只替换一次会改错地方。
            # 模板被改过导致没命中时，LINES 仍是空数组，宏安全退化为纯高亮。
            macro_src = macro_src.replace(
                'var LINES = /*__NM_LINES__*/[];',
                'var LINES = [' + ','.join(str(n) for n in lines) + '];', 1)
            run_macro = os.path.join(tempfile.gettempdir(), 'nm_highlight_run.jsee')
            with open(run_macro, 'w', encoding='utf-8') as f:
                f.write(macro_src)
            args += ['/mf', run_macro]
            print(f"🎯 标出 {len(lines)} 个问题行: {final_path} /mf {run_macro}")
        else:
            # 章节检测页的行号按钮：纯跳行，不跑高亮宏
            # （/mf 宏里会 SetActivePoint，和 /l 同时给会覆盖定位）
            try:
                jump_line = int(payload.get('line') or 0)
            except (TypeError, ValueError):
                jump_line = 0
            if jump_line > 0 and 'emeditor' in os.path.basename(editor_path).lower():
                args += ['/l', str(jump_line)]
                print(f"📍 跳到第 {jump_line} 行: {final_path}")

        subprocess.Popen(args)
        return jsonify({'success': True, 'message': '文件已打开'})
        
    except Exception as e:
        print(f"❌ 打开文件失败: {e}")
        return jsonify({'success': False, 'error': str(e)})



def human_size(num_bytes):
    """把字节数格式化为易读字符串（B/KB/MB/GB/TB/PB）。"""
    try:
        num_bytes = float(num_bytes)
    except (TypeError, ValueError):
        return '0 B'
    if num_bytes < 1024:
        return f"{num_bytes:.0f} B"
    num_bytes /= 1024
    for unit in ('KB', 'MB', 'GB', 'TB'):
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} PB"


def human_words(num):
    """把字数格式化为简略字符串：不足 1 万保留千分位，1 万以上按「万字」，1 亿以上按「亿字」。

    例：8888 → "8,888"；12345 → "1.2万字"；1234567 → "123万字"；1169930000 → "11.7亿字"。
    """
    try:
        num = int(num)
    except (TypeError, ValueError):
        return '0'
    if num < 10000:
        return f"{num:,}"
    yi = round(num / 100000000, 1)
    if yi >= 1:
        text = f"{yi:.1f}"
        if text.endswith('.0'):
            text = text[:-2]
        return f"{text}亿字"
    wan = round(num / 10000, 1)
    if wan >= 100:
        return f"{int(wan)}万字"
    text = f"{wan:.1f}"
    if text.endswith('.0'):
        text = text[:-2]
    return f"{text}万字"


def get_cache_stats():
    """首页「扫描管理」区块展示的缓存概览统计。"""
    global novel_data
    total_novels = len(novel_data)
    total_words = 0
    authors = set()
    tags = set()
    sites = set()
    image_novels = 0
    video_novels = 0
    audio_novels = 0
    for n in novel_data:
        try:
            total_words += int(n.get('word_count', 0) or 0)
        except (TypeError, ValueError):
            pass
        a = n.get('author')
        if a and a != '未知作者':
            authors.add(a)
        t = n.get('tags')
        if t:
            for tag in str(t).split(','):
                tag = tag.strip()
                if tag:
                    tags.add(tag)
                    if tag == '配图':
                        image_novels += 1
                    elif tag == '视频':
                        video_novels += 1
                    elif tag == '音频':
                        audio_novels += 1
        s = n.get('site')
        if s and s != '未知网站':
            sites.add(s)

    return {
        'total_novels': total_novels,
        'total_words': total_words,
        'total_words_text': human_words(total_words),
        'image_novels': image_novels,
        'video_novels': video_novels,
        'audio_novels': audio_novels,
        'authors': len(authors),
        'tags': len(tags),
        'sites': len(sites),
    }


# 正文里的封面/配图外链：「封面：https://…」这类写法，扫描时保留在 intro / preview 里
COVER_URL_RE = re.compile(r'(?:封面图?|配图)\s*[：:]\s*(https?://\S+)')
COVER_PLACEHOLDER = '/static/images/cover-placeholder.webp'


# 「每日推荐」封面挑选：与 Docker 版一致，真封面名 > 首图编号 > 其它，稳定可预测
_COVER_NAME_HINTS = ('cover', '封面', 'front', 'poster', 'folder')
_COVER_INDEX_HINTS = ('001', '01')


def _pick_cover_image(folder, max_depth=2, limit=60, name_filter=None):
    """在配图目录里挑一张当封面，返回 (所在子目录, 文件名)；没有返回 None。

    配图常按章节分子目录，所以浅层递归 2 层。排序固定，不会每次刷新换一张。
    name_filter：None=全部；'real'=只认真封面名图（cover/封面…）；
    'plain'=只看普通图（01 编号 / 其它，排除真封面名）。用于封面优先级分层。
    """
    candidates = []
    base_depth = folder.rstrip(os.sep).count(os.sep)
    try:
        for root, dirs, files in os.walk(folder):
            if root.rstrip(os.sep).count(os.sep) - base_depth >= max_depth:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for name in files:
                if name.startswith('.') or name.lower() in ('thumbs.db', 'desktop.ini'):
                    continue
                # 与 /api/local_image 的扩展名白名单保持一致，避免选出接口不认的图
                if os.path.splitext(name)[1].lower() in IMAGE_MEDIA_EXTENSIONS:
                    candidates.append((root, name))
    except OSError:
        return None

    if not candidates:
        return None

    def kind(low):
        if any(h in low for h in _COVER_NAME_HINTS):
            return 0            # 真封面名
        if any(h in low for h in _COVER_INDEX_HINTS):
            return 1            # 01 / 001 这类首图编号
        return 2                # 其它

    def rank(item):
        root, name = item
        return (kind(name.lower()), len(root), name.lower())

    if name_filter == 'real':
        candidates = [c for c in candidates if kind(os.path.splitext(c[1])[0].lower()) == 0]
    elif name_filter == 'plain':
        candidates = [c for c in candidates if kind(os.path.splitext(c[1])[0].lower()) != 0]
    if not candidates:
        return None

    return min(candidates, key=rank)


def pick_cover_initial(title, fallback='书'):
    """取书名首字用于占位封面。

    跳过数字、标点、空白和符号：「2012春之文祭」取「春」，「《暗河》」取「暗」，
    「2024」这种纯数字书名则退回第一个非空白字符（数字总比空着强）。
    """
    text = (title or '').strip()
    if not text:
        return fallback
    for ch in text:
        if ch.isalnum() and not ch.isdigit():
            return ch
    for ch in text:
        if not ch.isspace():
            return ch
    return fallback


# 手动封面扩展名（2026-12-08 同步自 Docker 版：小说目录 covers/ 与 TXT 同名图）
_MANUAL_COVER_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif')

# ===== 封面匹配：统一「候选名」模型（2026-12-17 重构，两版一致）=====
#
# 思路：一部书可能有多种叫法（《出轨》《出轨_同人续【1-3】》
# 《出轨_同人续：娇妻出轨日记》）。把书名拆成一串「候选名」，
# 按「与本名越相似优先级越高」排序，逐个去 covers/ 里找同名图 —— 命中即止。
# 规则只有一条：候选名 == 封面名。
#
# 候选名从哪来（每一步都是「书名减去一部分非书名成分」）：
#   1. 原名、去掉尾部注记（【1-20完】（完）第X部）
#   2. 主标题：切掉主副分隔符之后的副标题
#      分隔符：_ ＿ : ： — – － ｜ | 和不在字母数字中间的连字符 -
#   3. 主标题：切掉关系词（同人/番外/续/外传…）之后的衍生篇标记
#   4. 主标题：「之」作分隔符 —— 但其后必须是 2~6 字描述性副标题才切，
#      否则「绿帽之殇」「欲望之岛」这类独立作品会被误当成「绿帽」「欲望」的衍生篇
#   5. 书名以封面名开头（系列共用封面）：《心路难平1：换妻之心路》→《心路难平.webp》
#
# 「之」这一条是唯一的经验规则，其余都是「减法」，不需要维护词表。
import re as _re_cover

# 尾部注记：【1-20完】（完）第X部 —— 纯注记，不影响是哪本书
_COVER_TAIL_RE = _re_cover.compile(
    r'(\s*[【\[（(][^】\]）)]*[】\]）)]'
    r'|\s*第\s*[0-9一二三四五六七八九十百零两〇]+\s*[部卷册集篇季]\s*)+$')
# 主副标题分隔符
_COVER_SEP_CHARS = '_＿:：—–－｜|'
# 连字符：只在不是字母数字分隔时才当分隔符（避免砍掉「AV-01」这类番号）
_COVER_ASCII_HYPHEN_RE = _re_cover.compile(r'-(?![A-Za-z0-9])')
# 关系词：衍生篇标记（与 _SIM_RELATIONS 同义）
_COVER_RELATION_WORDS = ('同人', '同人番外', '同人续', '番外', '外传', '外篇',
                         '前传', '后传', '续集', '续篇')
# 「之」作分隔符时，其后副标题的长度范围
_COVER_ZHI_MIN, _COVER_ZHI_MAX = 2, 6


def _cover_bare_name(stem):
    """去掉书名尾部的注记：【1-20完】（完）第X部。"""
    prev, text = None, (stem or '').strip()
    while prev != text:
        prev = text
        text = _COVER_TAIL_RE.sub('', text).strip()
    return text


def _cover_candidate_names(stem):
    """书名的所有可能叫法，按「与本名越相似优先级越高」排序（长的在前）。"""
    names = []

    def add(name):
        name = name.strip()
        if name and name not in names:
            names.append(name)

    add(stem)
    bare = _cover_bare_name(stem)
    add(bare)

    # 切分点：主副分隔符 / 关系词 / 「之」
    cuts = set()
    for i, ch in enumerate(bare):
        if ch in _COVER_SEP_CHARS:
            cuts.add(i)
    for m in _COVER_ASCII_HYPHEN_RE.finditer(bare):
        cuts.add(m.start())
    for word in _COVER_RELATION_WORDS:
        pos = bare.find(word)
        if pos > 0:
            cuts.add(pos)
    for i, ch in enumerate(bare):
        if ch == '之' and i > 0:
            after = bare[i + 1:].strip()
            if _COVER_ZHI_MIN <= len(after) <= _COVER_ZHI_MAX:
                cuts.add(i)
    # 从右往左切：切点越靠右，主标题越长，越具体，优先级越高
    for i in sorted(cuts, reverse=True):
        add(bare[:i])
    return names


def _cover_attr_index(txt_stems):
    """预处理「封面归属」判定要用的书名索引（整库只算一遍）。

    原实现是拿每张封面去和全部书名逐一比对，并且每次比对都重算一遍
    _cover_candidate_names() / _cover_bare_name()。封面 ~1200 张、
    书 ~5300 本时就是 600 多万次重复计算，实测 22 秒，全部落在
    「准备扫描媒体标记」阶段（界面上表现为长时间不动）。
    这里整库算一次，封面查询退化成「1 次集合查询 + 两次 startswith 扫描」。
    """
    stems = list(txt_stems)
    candidate_names = set()
    bare_names = []
    for t in stems:
        candidate_names.update(_cover_candidate_names(t))
        bare_names.append(_cover_bare_name(t))
    return {'candidate_names': candidate_names,
            'bare_names': bare_names,
            'stems': stems}


def _cover_belongs_to_txt(cover_stem, index):
    """封面名 cover_stem 是否属于书库里某本书（反向判定，用于「多余封面」检测）。

    与 _find_manual_cover 对称：某本 TXT 的候选名里包含 cover_stem，
    或 TXT 书名以 cover_stem 开头（系列共用封面），就算归属成立。
    index 由 _cover_attr_index() 预先算好，**不要**在循环里重建。
    """
    if cover_stem in index['candidate_names']:
        return True
    if len(cover_stem) < 3:
        return False
    for bare in index['bare_names']:
        if bare.startswith(cover_stem):
            return True
    for t in index['stems']:
        if t.startswith(cover_stem):
            return True
    return False


def _find_manual_cover(filename):
    """在小说目录 covers/ 里找封面。

    统一候选模型：书名 → 候选名（长→短）→ 逐个精确匹配 covers/ → 命中即止。
    详见 _cover_candidate_names 上方注释。

    例：covers/ 放《出轨.webp》，则《出轨》《出轨_同人续【1-3】》
    《出轨_同人续：娇妻出轨日记【1-13完】》都能命中。
    反例：《妈妈的阳光沙滩》不会命中《妈妈的底线.webp》，
    《换妻日记》不会命中《换妻.webp》（两者不是同一部书）。
    返回文件名或空。
    """
    if not filename:
        return ''
    stem = os.path.splitext(filename)[0]
    covers_dir = os.path.join(NOVEL_DIR, 'covers')
    exts = {ext.lower() for ext in _MANUAL_COVER_EXTS}
    try:
        files = os.listdir(covers_dir)
    except OSError:
        return ''
    by_stem = {}
    for f in files:
        fstem, ext = os.path.splitext(f)
        if ext.lower() in exts:
            by_stem[fstem] = f

    # 1) 候选名精确匹配：长的候选优先（与本名越相似优先级越高）
    for name in _cover_candidate_names(stem):
        hit = by_stem.get(name)
        if hit:
            return hit

    # 2) 系列共用封面：书名以封面名开头（取最长的那个封面名）
    bare = _cover_bare_name(stem)
    best, best_key = '', (-1, 1 << 30)
    for fstem, f in by_stem.items():
        if len(fstem) < 3:
            continue
        if bare.startswith(fstem) or stem.startswith(fstem):
            key = (-len(fstem), len(fstem))
            if key < best_key:
                best, best_key = f, key
    return best


def resolve_cover_url(novel):
    """决定「每日推荐」卡片/详情页用什么封面，返回 (主URL, 兜底URL)。

    优先级（2026-12-14 调整，两版一致）：
      1. 手动封面：covers/ 下与 TXT 同名的图（精确同名 → 最长公共前缀系列图）
      2. 配图目录 *_images 的真封面名图（cover/封面/front/poster/folder）
      3. 正文封面外链 —— 此时兜底URL = 配图目录普通图，外链失效时前端 onerror 切换
      4. 配图目录其余图（01 编号 → 稳定排序第一张）
      5. 占位：主URL 与兜底URL 均为空，前端渲染 cover-placeholder.webp + 书名首字

    兜底URL 只在外链命中时给出；其余情况前端直接占位即可。
    """
    from urllib.parse import quote

    filename = novel.get('filename') or os.path.basename(str(novel.get('file_path') or ''))
    folder = novel.get('image_folder') or ''
    if not folder or not os.path.isdir(folder):
        # 详情页传进来的 base_info 来自 parse_file_content_fast()，只有从正文
        # 解析出的字段，**不含 image_folder**；这里按文件名现查一次
        # （与 Docker 版 find_cover_url 的做法一致），否则详情页永远没有封面。
        folder = (get_image_folder_for_novel(filename) if filename else None) or ''

    def _local_url(picked):
        if not picked:
            return ''
        sub_folder, name = picked
        return f"/api/local_image?folder={quote(sub_folder)}&name={quote(name)}"

    # 1) 手动封面 covers/（精确同名优先，系列书回退最长公共前缀）——优先级最高
    manual = _find_manual_cover(filename)
    if manual:
        return (f"/api/novel_cover/{quote(manual)}", '')

    # 2) 配图目录里的真封面名图（cover/封面…）
    if folder and os.path.isdir(folder):
        url = _local_url(_pick_cover_image(folder, name_filter='real'))
        if url:
            return (url, '')

    # 配图目录普通图（第 4 级主图，或第 3 级外链的兜底）
    plain_url = _local_url(_pick_cover_image(folder, name_filter='plain')) if folder and os.path.isdir(folder) else ''

    # 3) 正文封面外链；外链可能失效，带上配图普通图作兜底
    declared = str(novel.get('cover_url') or '').strip()
    if declared:
        return (declared, plain_url)
    text = (novel.get('intro') or '') + '\n' + (novel.get('preview') or '')
    match = COVER_URL_RE.search(text)
    if match:
        return (match.group(1), plain_url)

    # 4) 配图目录普通图
    if plain_url:
        return (plain_url, '')

    # 5) 占位
    return ('', '')


def pick_random_novel(exclude_work_id=None, prefer_rich=True):
    """随机挑一本书，供「每日推荐」区块使用（移植自 Docker 版）。

    prefer_rich=True 时优先从「有可用简介或预览」的书里挑，避免推荐出空卡片；
    候选为空时退回全量，保证一定能推荐出东西。
    exclude_work_id：避免「换一本」时抽到同一本。

    与 Docker 版的差异：桌面版没有封面图（无 cover_url）和作者马甲拆分
    （无 split_author_aliases），所以这里 author 用原值、不返回 aliases，
    卡片也不渲染封面。
    """
    if not novel_data:
        return None

    def _has_text(value):
        text = (value or '').strip()
        return bool(text) and text != '无简介'

    def _build(novel):
        base_info = novel
        title = base_info.get('title') or os.path.basename(str(base_info.get('file_path') or ''))
        # 简介优先；没有就用正文预览（预览是截取的正文开头，更适合「试读」）
        intro = ''
        for key in ('intro', 'preview'):
            if is_valid_intro(base_info.get(key)):
                intro = base_info[key].strip()
                break
        if not intro:
            preview = (base_info.get('preview') or '').strip()
            intro = preview if preview and preview != '无简介' else ''

        tags = [t.strip() for t in (base_info.get('tags') or '').split(',')
                if t.strip() and t.strip() != '无']

        # 有配图目录时才给「打开文件夹」按钮（与详情页 has_images 的做法一致）
        image_folder = base_info.get('image_folder') or ''
        has_images = bool(image_folder and os.path.isdir(image_folder))

        cover_url, cover_fallback = resolve_cover_url(base_info)

        return {
            'work_id': base_info.get('work_id', ''),
            'title': title,
            'author': base_info.get('author') or '未知作者',
            'site': base_info.get('site') or '未知网站',
            'word_count': base_info.get('word_count', 0),
            'publish_date': base_info.get('publish_date') or '未知',
            'progress': base_info.get('progress') or '',
            'tags': tags,
            'intro': intro,
            'file_path': base_info.get('file_path', ''),
            # 封面：配图真封面名图 → 手动封面 → 外链 → 配图普通图 → 占位
            'cover_url': cover_url,
            'cover_fallback': cover_fallback,
            'has_images': has_images,
            'image_folder': image_folder if has_images else '',
        }

    candidates = novel_data
    if exclude_work_id:
        filtered = [n for n in novel_data if n.get('work_id') != exclude_work_id]
        # 只剩一本时就用它，否则「换一本」会没结果
        if filtered:
            candidates = filtered

    if prefer_rich:
        rich = [n for n in candidates
                if is_valid_intro(n.get('intro')) or _has_text(n.get('preview'))]
        if rich:
            candidates = rich

    return _build(random.choice(candidates))


@app.route('/api/random_novel')
def api_random_novel():
    """随机推荐一本书（供「每日推荐」区块的「换一本」使用）。

    桌面版本地单人使用、无登录鉴权，所以这里不做 is_authenticated 校验。
    """
    exclude = (request.args.get('exclude') or '').strip()
    novel = pick_random_novel(exclude_work_id=exclude or None)
    if not novel:
        return jsonify({'success': False, 'message': '书库为空，请先扫描目录'})

    novel_path = (novel.get('file_path') or '').lstrip('/')
    # 带上首页当前的列表状态（页码/筛选/排序）：否则从随机卡片点进书，
    # 「返回列表」只能退回第 1 页。
    novel['detail_url'] = detail_url_with_state(novel_path)
    novel['read_url'] = read_url_with_state(novel_path)
    return jsonify({'success': True, 'novel': novel})


@app.route('/', methods=['GET', 'POST'])
def index():
    global novel_data, scan_progress
    
    date_format = CONFIG.get('date_format', 'YYYY-MM-DD')
    records = load_reading_records()
    recent_records = sorted(records.values(), key=lambda x: x.get('timestamp', 0), reverse=True)[:10]

    cache_stats = get_cache_stats()
    scan_stats = load_scan_stats()
    
    authors, tags, sites = get_filter_options_cached()
    
    search_author = request.args.get('author', '').strip()
    search_tag = request.args.get('tag', '').strip()
    search_site = request.args.get('site', '').strip()
    search_text = request.args.get('search', '').strip()
    
    filtered_data = novel_data.copy()
    
    if search_text:
        # 分层过滤 + 相关度排序（2026-12-17）：书名/作者命中优先，
        # 两者全无才放宽到 标签/站点/简介。详见 search_novels 上方注释。
        filtered_data, _search_mode = search_novels(filtered_data, search_text)
    
    if search_author:
        # 作者筛选要认马甲：详情页点「sharehersex」会带 ?author=sharehersex，
        # 但书里的 author 存的是「了了了（sharehersex）」，用 == 精确匹配必然筛出 0 本。
        # 用身份映射把主名和马甲并为一组，点主名或点马甲都能列出这个人的全部书
        # （与 NAS 版行为一致）。下拉里选的原始整串不在映射中，走下面的精确匹配兜底。
        author_group = build_author_identity_map().get(search_author)
        if author_group:
            filtered_data = [n for n in filtered_data
                             if author_group.intersection(author_names_of(n.get('author') or ''))]
        else:
            filtered_data = [n for n in filtered_data if n.get('author', '未知作者') == search_author]
    
    if search_tag:
        filtered_data = [n for n in filtered_data if search_tag in str(n.get('tags', '')).split(',')]
    
    if search_site:
        filtered_data = [n for n in filtered_data if n.get('site', '未知网站') == search_site]
    
    sort_by = request.args.get('sort')
    sort_order = request.args.get('order')
    
    if not sort_by:
        sort_by = CONFIG.get('default_sort_by', 'title')
    if not sort_order:
        sort_order = CONFIG.get('default_sort_order', 'asc')
    
    def get_sort_key(novel):
        if sort_by == 'author':
            key = novel.get('author', '未知作者')
        elif sort_by == 'site':
            key = novel.get('site', '未知网站')
        elif sort_by == 'date':
            publish_date = novel.get('publish_date', '')
            if publish_date and publish_date != '未知':
                key = publish_date
            else:
                key = novel.get('filename', '')
        elif sort_by == 'word_count':
            key = novel.get('word_count', 0)
        else:
            key = novel.get('title', '')
        
        if key is None:
            key = ''
        
        if sort_by == 'word_count':
            return key
        
        if isinstance(key, str):
            return key.lower()
        return key
    
    reverse_order = (sort_order == 'desc')
    filtered_data.sort(key=get_sort_key, reverse=reverse_order)
    
    page = request.args.get('page', 1, type=int)
    per_page = PER_PAGE
    
    total = len(filtered_data)
    start = (page - 1) * per_page
    end = start + per_page
    paginated_data = [n.copy() for n in filtered_data[start:end]]
    
    pagination = {
        'page': page,
        'per_page': per_page,
        'total': total,
        'pages': (total + per_page - 1) // per_page
    }
    
    for novel in paginated_data:
        # 🔥 标记文件状态
        fp = novel.get('file_path', '')
        if fp and os.path.exists(fp):
            try:
                cached_mtime = float(novel.get('mtime', 0))
                real_mtime = os.path.getmtime(fp)
                if cached_mtime and abs(cached_mtime - real_mtime) > 1:
                    novel['stale'] = True
            except (OSError, TypeError, ValueError):
                novel['missing'] = True
        else:
            novel['missing'] = True
        
        if novel.get('publish_date') and novel['publish_date'] != '未知':
            publish_date = novel['publish_date']
            match = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', publish_date)
            if match:
                year, month, day = match.groups()
                month = month.zfill(2)
                day = day.zfill(2)
                
                if date_format == 'YYYY-MM-DD':
                    novel['publish_date'] = f"{year}-{month}-{day}"
                elif date_format == 'YYYY/MM/DD':
                    novel['publish_date'] = f"{year}/{month}/{day}"
                elif date_format == 'YYYY年MM月DD日':
                    novel['publish_date'] = f"{year}年{month}月{day}日"

    # 作者列：主名和马甲各自都是可点的作者（点了各自筛出这个人的全部书）。
    # 和 Docker 版一致：用 author_links 承载 [{name, is_alias}]，模板直接渲染成链接，
    # 不再把「金鳞庸人（uwkuk8k,财狼少年）」整串塞进一列靠 JS 拆括号。
    for novel in paginated_data:
        raw_author = novel.get('author') or ''
        main_author, aliases = split_author_aliases(raw_author)
        main_author = main_author or raw_author or '未知作者'

        links = [{'name': main_author, 'is_alias': False}]
        links += [{'name': a, 'is_alias': True} for a in aliases]

        novel['author_main'] = main_author
        novel['author_aliases'] = aliases
        novel['author_full'] = raw_author
        novel['author_links'] = links

    return render_template('index.html',
        novels=paginated_data,
        authors=authors,
        tags=tags,
        sites=sites,
        recent_records=recent_records, 
        total_count=len(novel_data),
        filtered_count=total,
        pagination=pagination, 
        search_author=search_author,
        search_tag=search_tag,
        search_site=search_site,
        search_text=search_text,
        novel_dir=NOVEL_DIR,
        sort_by=sort_by,
        sort_order=sort_order,
        cache_stats=cache_stats,
        scan_stats=scan_stats,
        # 主页书名高亮词（配置页可改），注入给 main.js
        title_highlight_words=CONFIG.get('title_highlight_words', DEFAULT_CONFIG['title_highlight_words']),
        # 每次刷新页面随机推荐一本；「换一本」按钮再走 /api/random_novel
        random_novel=pick_random_novel()
    )


@app.route('/novel_detail/<path:file_path>')
def novel_detail(file_path):
    import urllib.parse
    
    file_path = urllib.parse.unquote(file_path)
    print(f"📂 原始路径：{file_path}")
    
    filename = safe_basename(file_path)

    if os.path.exists(file_path) and is_path_within(NOVEL_DIR, file_path):
        actual_path = os.path.realpath(file_path)
    else:
        try:
            actual_path = safe_join(NOVEL_DIR, filename)
        except ValueError:
            return render_missing_page(file_path, 'error')

        if not os.path.exists(actual_path):
            for root, dirs, files in os.walk(NOVEL_DIR):
                if filename in files:
                    candidate = os.path.join(root, filename)
                    if is_path_within(NOVEL_DIR, candidate):
                        actual_path = candidate
                    break
    print(f"📂 实际路径：{actual_path}")
    
    # ===== 🔥 文件有效性校验 =====
    if not os.path.exists(actual_path):
        logger.warning(f"详情页：文件不存在 {actual_path}")
        return render_missing_page(actual_path, 'deleted')
    
    if not os.path.isfile(actual_path):
        logger.warning(f"详情页：路径不是文件 {actual_path}")
        return render_missing_page(actual_path, 'deleted')
    
    if not is_file_readable(actual_path):
        logger.warning(f"详情页：文件不可读 {actual_path}")
        return render_missing_page(actual_path, 'error')
    
    # 对比 mtime，判断缓存是否过期
    cached_novel = next(
        (n for n in novel_data
         if os.path.basename(n.get('file_path', '')) == filename),
        None
    )
    if cached_novel:
        try:
            cached_mtime = float(cached_novel.get('mtime', 0))
            current_mtime = os.path.getmtime(actual_path)
            if cached_mtime and abs(cached_mtime - current_mtime) > 1:
                logger.warning(
                    f"详情页：文件已更新但缓存未同步 {filename} "
                    f"(缓存mtime={cached_mtime}, 实际mtime={current_mtime})"
                )
                return render_missing_page(actual_path, 'modified')
        except (OSError, TypeError, ValueError):
            return render_missing_page(actual_path, 'error')
    
    # 检测配图文件夹
    has_images = False
    image_folder = get_image_folder_for_novel(filename)
    if image_folder and os.path.exists(image_folder):
        # 检查是否有图片文件
        image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg'}
        try:
            for f in os.listdir(image_folder):
                ext = os.path.splitext(f)[1].lower()
                if ext in image_extensions:
                    has_images = True
                    break
        except Exception:
            has_images = False
    
    if os.path.exists(actual_path):
        current_hash = get_file_hash(actual_path)
        
        if actual_path in chapter_cache:
            cached_info = chapter_cache[actual_path]
            cached_hash = cached_info.get('file_hash', '') if isinstance(cached_info, dict) else ''
            if cached_hash != current_hash:
                print(f"🗑️ 清除过期章节缓存")
                del chapter_cache[actual_path]
        
        if actual_path in tag_parse_cache:
            cached_hash, _ = tag_parse_cache[actual_path]
            if cached_hash != current_hash:
                print(f"🗑️ 清除过期标签缓存")
                del tag_parse_cache[actual_path]
    
    detail_info = parse_novel_details(actual_path)
    base_info = parse_file_content_fast(actual_path)
    
    # ===== 简介 / 预览：多级兜底，确保不会因为某条缓存坏了就显示"无简介" =====
    final_intro = '无简介'

    # 1) 优先用章节解析里的简介（已校验有效）
    detail_intro = detail_info.get('intro') or ''
    if detail_intro and detail_intro != '无简介' and is_valid_intro(detail_intro):
        final_intro = detail_intro

    # 2) 退回快速解析里的简介
    if final_intro == '无简介':
        base_intro = base_info.get('intro') or ''
        if base_intro and base_intro != '无简介' and is_valid_intro(base_intro):
            final_intro = base_intro

    # 3) 都无效 → 直接从文件重新提取（依赖文件真实编码，避免乱码）
    fallback_lines = None

    def _read_fallback_lines():
        """按真实编码读取文件头，供简介/预览兜底共用（只读一次）

        ⚠️ 必须用文件真实路径 actual_path：file_path 是 URL 里的那串
        （可能是相对名，且在 /read 路由里已被 unquote 过），直接 open
        会落到进程 CWD 上，抛异常后简介兜底静默失效。
        """
        nonlocal fallback_lines
        if fallback_lines is None:
            with open(actual_path, 'r', encoding=detect_encoding(actual_path),
                      errors='ignore') as f:
                fallback_lines = re.split(r'\r?\n|\r', f.read(65536))
        return fallback_lines

    if final_intro == '无简介':
        try:
            final_intro = extract_intro_clean(_read_fallback_lines())
            if final_intro != '无简介':
                # 回写缓存，避免每次打开都重算
                if actual_path in chapter_cache and isinstance(chapter_cache[actual_path], dict):
                    chapter_cache[actual_path]['intro'] = final_intro
                if actual_path in tag_parse_cache:
                    _, cached_result = tag_parse_cache[actual_path]
                    if isinstance(cached_result, dict):
                        cached_result['intro'] = final_intro
                print(f"♻️ 兜底重新提取简介: {final_intro[:50]}")
        except Exception as e:
            logger.error(f"重新提取简介失败: {e}")

    if final_intro != '无简介' and not is_valid_intro(final_intro):
        # 校验不过说明是误截内容，当作没有简介，交给预览显示
        print(f"⚠️ 简介校验不通过，改用正文预览: {final_intro[:30]}")
        final_intro = '无简介'

    # 详情页与快速解析共享同一份简介，避免两个页面显示不一致
    base_info['intro'] = final_intro
    detail_info['intro'] = final_intro

    final_preview = None
    if final_intro == '无简介':
        if detail_info.get('preview'):
            final_preview = detail_info['preview']
        elif base_info.get('preview'):
            final_preview = base_info['preview']
        else:
            # 兜底：直接从文件重新提取正文开头
            try:
                final_preview = extract_preview_clean(_read_fallback_lines())
            except Exception as e:
                logger.error(f"提取预览失败: {e}")
    
    link = base_info.get('link', '')
    if link and not link.startswith(('http://', 'https://')):
        link = 'https://' + link
        print(f"🔗 链接已修复: {link}")
    
    date_format = CONFIG.get('date_format', 'YYYY-MM-DD')
    publish_date = base_info.get('publish_date', '未知')
    
    if publish_date != '未知':
        match = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', publish_date)
        if match:
            year, month, day = match.groups()
            month = month.zfill(2)
            day = day.zfill(2)
            if date_format == 'YYYY-MM-DD':
                publish_date = f"{year}-{month}-{day}"
            elif date_format == 'YYYY/MM/DD':
                publish_date = f"{year}/{month}/{day}"
            elif date_format == 'YYYY年MM月DD日':
                publish_date = f"{year}年{month}月{day}日"
    
    back_page = request.args.get('page', 1, type=int)
    search_text = request.args.get('search', '')
    search_author = request.args.get('author', '')
    search_tag = request.args.get('tag', '')
    search_site = request.args.get('site', '')
    # 排序跟着走：否则从「字数倒序第 3 页」进来，返回列表会被默认排序重排
    sort_by = request.args.get('sort', '')
    sort_order = request.args.get('order', '')
    
    # 路径交给模板里的 url_for 编码一次就够了（下面 file_path=filename）。
    # 以前这里 quote 一次、url_for 又编一次，链接会变成 %25E7（长度翻倍），
    # 靠 read_chapter 里的 unquote 恰好抵消才没出事 —— 属于历史债，别再加回来。

    # 相似书籍：扩展阅读用，无结果时模板整块不渲染
    similar_novels = build_similar_urls(
        find_similar_novels(
            base_info['title'], base_info['author'], base_info['tags'],
            exclude_path=actual_path
        ),
        page=back_page, search=search_text, author=search_author,
        tag=search_tag, site=search_site, sort=sort_by, order=sort_order
    )

    # 作者：和首页一致，主名与马甲各自是链接，点了都筛出这个人的全部书
    detail_main_author, detail_aliases = split_author_aliases(base_info['author'])
    detail_main_author = detail_main_author or base_info['author'] or '未知作者'
    detail_author_links = [{'name': detail_main_author, 'is_alias': False}]
    detail_author_links += [{'name': a, 'is_alias': True} for a in detail_aliases]

    # 继续阅读：阅读记录的键是「正斜杠绝对路径」，与 actual_path 归一化后比对
    _read_key = (actual_path or '').replace('\\', '/')
    _reading = load_reading_records().get(_read_key) or {}
    resume_line = _reading.get('line_number')
    # 章节名常带尾部标点（如「第4节·」），按钮上看着脏，掐掉
    resume_label = (_reading.get('chapter_text') or '').strip().strip('·・.。、-—_ ')

    _cover_url, _cover_fallback = resolve_cover_url(base_info)
    return render_template('novel_detail.html',
        title=base_info['title'],
        cover_url=_cover_url,
        cover_fallback=_cover_fallback,
        cover_initial=pick_cover_initial(base_info.get('title')),
        resume_line=resume_line,
        resume_label=resume_label,
        author=base_info['author'],
        author_main=detail_main_author,
        author_links=detail_author_links,
        site=base_info['site'],
        word_count=base_info['word_count'],
        publish_date=publish_date,
        sort_by=sort_by,
        sort_order=sort_order,
        file_path=filename,
        link=link,
        intro=final_intro,          # 🔥 改用 final_intro
        preview=final_preview,      # 🔥 新增
        all_chapters=detail_info['all_chapters'],
        chapters_level1=detail_info['chapters_level1'],
        chapters_level2=detail_info['chapters_level2'],
        chapters_level3=detail_info['chapters_level3'],
        tags=base_info['tags'],
        back_page=back_page,
        search_text=search_text,
        search_author=search_author,
        search_tag=search_tag,
        search_site=search_site,
        has_images=has_images,
        similar_novels=similar_novels
    )


@app.route('/read/<path:file_path>/<int:line_number>')
def read_chapter(file_path, line_number):
    import urllib.parse

    file_path = urllib.parse.unquote(file_path)
    filename = os.path.basename(file_path)
    full_path = os.path.join(NOVEL_DIR, filename)

    # ===== 🔥 文件有效性校验 =====
    if not os.path.exists(full_path) or not os.path.isfile(full_path):
        logger.warning(f"阅读页：文件不存在 {full_path}")
        return render_missing_page(full_path, 'deleted')

    file_path = full_path
    print(f"✅ 阅读文件: {file_path}")

    if not is_file_readable(file_path):
        logger.warning(f"阅读页：文件不可读 {file_path}")
        return render_missing_page(file_path, 'error')

    back_page = request.args.get('list_page', 1, type=int)
    search_text = request.args.get('search', '')
    search_author = request.args.get('author', '')
    search_tag = request.args.get('tag', '')
    search_site = request.args.get('site', '')
    # 排序跟着走，翻章不能丢，否则最后点「返回列表」会被默认排序重排
    sort_by = request.args.get('sort', '')
    sort_order = request.args.get('order', '')

    file_size = os.path.getsize(file_path)
    try:
        max_read_bytes = int(CONFIG.get('max_file_size_mb', 100) or 100) * 1024 * 1024
    except (TypeError, ValueError):
        max_read_bytes = 100 * 1024 * 1024
    if max_read_bytes and file_size > max_read_bytes:
        return "文件过大，无法在线阅读"

    try:
        page = request.args.get('page', 1, type=int) or 1
        # 无缝翻页（AutoPager 式预加载）请求：只取内容、不写阅读进度，
        # 否则用户还没读到就先把进度写成下一页开头，进度会虚高。
        is_autoload = request.args.get('autoload') == '1'
        current_file_hash = get_file_hash(file_path)

        cache_cleared = False
        cached_info = chapter_cache.get(file_path)
        if cached_info is not None:
            cached_hash = cached_info.get('file_hash', '') if isinstance(cached_info, dict) else ''
            cached_intro = cached_info.get('intro', '') if isinstance(cached_info, dict) else ''
            if cached_hash != current_file_hash:
                print(f"🔄 检测到文件被修改，清除章节缓存: {os.path.basename(file_path)}")
                chapter_cache.pop(file_path, None)
                cache_cleared = True
            elif cached_intro and cached_intro != '无简介' and not is_valid_intro(cached_intro):
                # 旧版本写进去的坏简介：文件没变，但缓存内容是错的
                print(f"🗑️ 清除损坏的章节缓存（简介无效）: {os.path.basename(file_path)}")
                chapter_cache.pop(file_path, None)

        if file_path in tag_parse_cache:
            cached_hash, cached_result = tag_parse_cache[file_path]
            cached_intro = cached_result.get('intro', '') if isinstance(cached_result, dict) else ''
            if cached_hash != current_file_hash:
                del tag_parse_cache[file_path]
            elif cached_intro and cached_intro != '无简介' and not is_valid_intro(cached_intro):
                print(f"🗑️ 清除损坏的标签缓存（简介无效）: {os.path.basename(file_path)}")
                del tag_parse_cache[file_path]

        if cache_cleared:
            records = load_reading_records()
            file_key = file_path.replace('\\', '/')
            old_chapter_text = records.get(file_key, {}).get('chapter_text', '')
            if old_chapter_text:
                found = False
                read_encoding = detect_encoding(file_path)
                try:
                    with open(file_path, 'r', encoding=read_encoding, errors='ignore') as f:
                        for i, line in enumerate(f):
                            if line.strip() == old_chapter_text.strip():
                                line_number = i + 1
                                found = True
                                print(f"✅ 智能恢复章节: '{old_chapter_text[:30]}...' -> 行{line_number}")
                                break
                            if i > 50000:
                                break
                    if not found:
                        print("⚠️ 未找到原章节，从第1行开始")
                        line_number = 1
                except Exception as e:
                    print(f"⚠️ 智能恢复章节失败：{e}")
                    line_number = 1

        detail_info = parse_novel_details(file_path)
        encoding = detail_info.get('encoding') or detect_encoding(file_path)
        line_index = get_line_index(file_path, encoding)
        total_lines = detail_info.get('line_count') or line_index.get('line_count') or 1

        all_chapters = detail_info.get('all_chapters') or []
        if not all_chapters:
            all_chapters = [{'text': '全文阅读', 'line_number': 1, 'level': 1}]
            detail_info['all_chapters'] = all_chapters

        is_virtual_chapter = (len(all_chapters) == 1 and
                              all_chapters[0].get('text') == '全文阅读')

        current_chapter = None
        prev_chapter = None
        next_chapter = None
        chapter_index = -1

        if is_virtual_chapter:
            current_chapter = all_chapters[0]
            chapter_index = 0
            line_number = max(1, min(int(current_chapter.get('line_number', 1)), total_lines))
            current_chapter['line_number'] = line_number
            print(f"📖 虚拟章节模式: line_number 修正为 {line_number}")
        else:
            for i, chapter in enumerate(all_chapters):
                if int(chapter.get('line_number', 1)) <= line_number:
                    current_chapter = chapter
                    chapter_index = i
                else:
                    break

            # 兜底：line_number 落在第一个章节标题之前（例如进入时 line_number=1
            # 而文件开头是书名/作者/简介，首章标题在第 N 行）。上面的循环一次都没命中，
            # 必须显式回退到第一章——注意不能在这里 return，后面还要据此算 prev/next。
            if current_chapter is None and all_chapters:
                current_chapter = all_chapters[0]
                chapter_index = 0
                print("⚠️ 未找到匹配章节，使用第一个章节")

            if current_chapter:
                # 上一章/下一章跳过空章节（只有标题没有正文），
                # 避免阅读页的 ◀ ▶ 按钮把用户带到空白页。
                # 找不到非空章节时退回相邻章节，保证按钮不会凭空消失。
                if chapter_index > 0:
                    prev_chapter = next(
                        (c for c in reversed(all_chapters[:chapter_index])
                         if not c.get('is_empty')),
                        all_chapters[chapter_index - 1]
                    )
                if chapter_index < len(all_chapters) - 1:
                    next_chapter = next(
                        (c for c in all_chapters[chapter_index + 1:]
                         if not c.get('is_empty')),
                        all_chapters[chapter_index + 1]
                    )
                line_number = current_chapter['line_number']

        if current_chapter:
            chapter_start_line = max(1, int(current_chapter.get('line_number', 1)))
            chapter_end_line = total_lines
            for chapter in all_chapters:
                next_line = int(chapter.get('line_number', total_lines + 1))
                if next_line > chapter_start_line:
                    chapter_end_line = next_line - 1
                    break

            # 已经在整章维度做过跨行高亮（分页前），末尾就不要按页再跑一遍，
            # 否则重复包裹 span，行内标签会不配对。
            lines_highlighted = False

            if is_virtual_chapter:
                # 无章节结构时按行分页，避免把整本小说读进内存。
                lines_per_page = CONFIG.get('virtual_lines_per_page')
                if not lines_per_page:
                    # 没有显式配置时，按每行约 30 字估算，尽量接近 words_per_page 的阅读量
                    lines_per_page = int(WORDS_PER_PAGE / 30) if WORDS_PER_PAGE else 300
                lines_per_page = max(50, min(2000, int(lines_per_page)))
                start_offset = chapter_start_line - 1
                virtual_total = max(1, total_lines - start_offset)
                total_pages = max(1, (virtual_total + lines_per_page - 1) // lines_per_page)
                page = max(1, min(page, total_pages))

                start_line = start_offset + (page - 1) * lines_per_page + 1
                end_line = min(start_offset + page * lines_per_page, total_lines)

                # 页首可能落在跨行引号/括号段落中间（左引号在上一页），
                # 页尾也可能把段落切断（右引号在下一页）—— 所以前后各扩一圈再裁回本页。
                # 高亮器每行输出各自闭合的 span、行数不变，任意切片都是合法 HTML。
                lookback = min(VIRTUAL_HIGHLIGHT_LOOKBACK,
                               max(0, start_line - chapter_start_line))
                ahead = min(VIRTUAL_HIGHLIGHT_LOOKBACK, max(0, total_lines - end_line))
                raw_lines = read_line_range(file_path, start_line - lookback,
                                            end_line + ahead, index=line_index)
                ctx_lines = [line.lstrip(' \t\u3000') if line.strip() else ''
                             for line in raw_lines]
                highlighted = highlight_crossline_brackets('\n'.join(ctx_lines)).split('\n')
                page_len = end_line - start_line + 1
                current_lines = highlighted[lookback:lookback + page_len]
                lines_highlighted = True
                prev_page = page - 1 if page > 1 else None
                next_page = page + 1 if page < total_pages else None
            else:
                chapter_lines = read_line_range(file_path, chapter_start_line, chapter_end_line, index=line_index)
                processed_lines = [line.lstrip(' \t\u3000') if line.strip() else '' for line in chapter_lines]

                total_words = sum(len(line) for line in chapter_lines)
                if total_words > WORDS_PER_PAGE:
                    # 跨行引号/括号必须按「整章」配对后再切页：
                    # 若按页各跑一遍，页首正好落在长引号段落中间时，左引号在上页、
                    # 本页只剩右引号，正则配不上对，整段高亮就丢了。
                    # 高亮器对每一行输出各自闭合的 span、不改变行数，
                    # 所以下面按「原始行字数」算出的切页下标依然有效。
                    processed_lines = highlight_crossline_brackets(
                        '\n'.join(processed_lines)).split('\n')
                    lines_highlighted = True

                    prefix = [0]
                    for line in chapter_lines:
                        prefix.append(prefix[-1] + len(line))

                    boundaries = [0]
                    start_idx = 0
                    n = len(chapter_lines)
                    while start_idx < n:
                        target = prefix[start_idx] + WORDS_PER_PAGE
                        end_idx = bisect_left(prefix, target, lo=start_idx + 1)
                        if end_idx > n:
                            end_idx = n
                        if end_idx <= start_idx:
                            end_idx = min(start_idx + 1, n)
                        boundaries.append(end_idx)
                        start_idx = end_idx

                    total_pages = max(1, len(boundaries) - 1)
                    page = max(1, min(page, total_pages))
                    start_idx = boundaries[page - 1]
                    end_idx = boundaries[page]

                    current_lines = processed_lines[start_idx:end_idx]
                    start_line = chapter_start_line + start_idx
                    end_line = chapter_start_line + end_idx - 1
                    prev_page = page - 1 if page > 1 else None
                    next_page = page + 1 if page < total_pages else None
                else:
                    current_lines = processed_lines
                    start_line = chapter_start_line
                    end_line = chapter_end_line
                    total_pages = 1
                    prev_page = None
                    next_page = None
        else:
            # 兜底：当前无匹配章节（如全书无有效章节结构的纯文本小说）。
            # 复用「全文阅读」虚拟章节的估算方式，按 words_per_page 近似换算行数，
            # 不再写死 300 行，使配置页的「每页显示字数」对它同样生效。
            lines_per_page = CONFIG.get('virtual_lines_per_page')
            if not lines_per_page:
                # 没有显式配置时，按每行约 30 字估算，尽量接近 words_per_page 的阅读量
                lines_per_page = int(WORDS_PER_PAGE / 30) if WORDS_PER_PAGE else 300
            lines_per_page = max(50, min(2000, int(lines_per_page)))
            total_pages = max(1, (total_lines + lines_per_page - 1) // lines_per_page)
            page = max(1, min(page, total_pages))
            start_idx = (page - 1) * lines_per_page
            end_idx = min(start_idx + lines_per_page, total_lines)
            raw_lines = read_line_range(file_path, start_idx + 1, end_idx, index=line_index)
            current_lines = [line.lstrip(' \t\u3000') if line.strip() else '' for line in raw_lines]
            start_line = start_idx + 1
            end_line = end_idx
            prev_page = page - 1 if page > 1 else None
            next_page = page + 1 if page < total_pages else None

        if current_lines and not lines_highlighted:
            full_text = '\n'.join(current_lines)
            processed_text = highlight_crossline_brackets(full_text)
            current_lines = processed_text.split('\n')

        if file_path in tag_parse_cache:
            cached_hash, base_info = tag_parse_cache[file_path]
        else:
            base_info = parse_file_content_fast(file_path)

        chapter_text = '全文阅读' if is_virtual_chapter else (current_chapter['text'] if current_chapter else '正文')

        if CONFIG.get('auto_save_progress', True) and not is_autoload:
            records = load_reading_records()
            file_key = file_path.replace('\\', '/')
            records[file_key] = {
                'title': base_info['title'],
                'author': base_info['author'],
                'line_number': line_number,
                'chapter_text': chapter_text,
                'timestamp': time.time(),
                'file_path': file_path,
                'page': page,
                'total_pages': total_pages,
                'is_virtual': is_virtual_chapter
            }
            save_success = save_reading_records(records)
        elif is_autoload:
            # 无缝翻页预加载：不写进度（等用户真正滚到那一页再由前端上报）
            save_success = True
        else:
            save_success = True

        # ===== 预取下一章（后台线程，不阻塞本次响应）=====
        # 多数情况下用户会继续往下读，提前把下一章读进行缓存，翻章时不必再等磁盘。
        if next_chapter and not is_virtual_chapter:
            def _prefetch_next():
                try:
                    n_start = max(1, int(next_chapter.get('line_number', 1)))
                    n_end = total_lines
                    for ch in all_chapters:
                        nl = int(ch.get('line_number', total_lines + 1))
                        if nl > n_start:
                            n_end = nl - 1
                            break
                    read_line_range(file_path, n_start, n_end, index=line_index)
                except Exception:
                    pass

            threading.Thread(target=_prefetch_next, daemon=True).start()

    except Exception as e:
        print(f"❌ 读取文件失败：{str(e)}")
        traceback.print_exc()
        return f"读取文件失败：{str(e)}"

    filename_for_template = os.path.basename(file_path)

    # 相似书籍：只在全书最后一页出现（没有下一章也没有下一页）
    try:
        at_the_end = (next_chapter is None and next_page is None)
    except NameError:
        at_the_end = False
    similar_novels = []
    if at_the_end:
        similar_novels = build_similar_urls(
            find_similar_novels(
                base_info['title'], base_info['author'], base_info['tags'],
                exclude_path=file_path
            ),
            page=back_page, search=search_text, author=search_author,
            tag=search_tag, site=search_site
        )

    # 翻页会跳过 is_empty 章节（"第二部"这类纯分隔标题）。
    # 把被跳过的标题传给前端，自动续读跨章时插一行提示，避免悄无声息跳过。
    skipped_empty_titles = []
    if next_chapter is not None and all_chapters:
        try:
            n_idx = next(i for i, c in enumerate(all_chapters) if c is next_chapter)
            start = max(0, chapter_index + 1)
            skipped_empty_titles = [c.get('text', '') for c in all_chapters[start:n_idx]
                                    if c.get('is_empty')]
        except StopIteration:
            pass

    return render_template('read_chapter.html',
        title=base_info['title'],
        author=base_info['author'],
        sort_by=sort_by,
        sort_order=sort_order,
        file_path=filename_for_template,
        content_lines=current_lines,
        start_line=start_line,
        end_line=end_line,
        total_lines=total_lines,
        all_chapters=all_chapters,
        current_chapter=current_chapter,
        prev_chapter=prev_chapter,
        next_chapter=next_chapter,
        page=page,
        total_pages=total_pages,
        prev_page=prev_page,
        next_page=next_page,
        # 无缝续读用：跨章进度上报与空章节跳过提示
        chapter_index=chapter_index,
        total_chapters=len(all_chapters) if all_chapters else 0,
        skipped_empty=skipped_empty_titles,
        # 无缝续读开关（全局 CONFIG，配置页与阅读页抽屉共用）
        auto_next_page=CONFIG.get('auto_next_page', True),
        auto_next_chapter=CONFIG.get('auto_next_chapter', False),
        file_size=file_size,
        save_success=save_success,
        user_prefs={
            'font_size': CONFIG.get('font_size', 24),
            'font_family': 'system-ui',
            'line_height': CONFIG.get('line_height', 1.8),
            # 分元素字体（自定义高亮标点符号字体）：从全局配置读取，空 = 跟随正文
            'body_font_family': CONFIG.get('body_font_family', ''),
            'title_font_family': CONFIG.get('title_font_family', ''),
            'double_quote_font_family': CONFIG.get('double_quote_font_family', ''),
            'single_quote_font_family': CONFIG.get('single_quote_font_family', ''),
            'bracket_font_family': CONFIG.get('bracket_font_family', ''),
            'square_bracket_font_family': CONFIG.get('square_bracket_font_family', ''),
            'square_bracket_1_font_family': CONFIG.get('square_bracket_1_font_family', ''),
            'hollow_bracket_font_family': CONFIG.get('hollow_bracket_font_family', ''),
            'book_font_family': CONFIG.get('book_font_family', ''),
            # 分元素 加粗/斜体（默认对齐桌面 reader.css 现状，仅「偏离默认」才注入覆盖）
            'body_bold': CONFIG.get('body_bold', False),
            'body_italic': CONFIG.get('body_italic', False),
            'title_bold': CONFIG.get('title_bold', False),
            'title_italic': CONFIG.get('title_italic', False),
            'double_quote_bold': CONFIG.get('double_quote_bold', False),
            'double_quote_italic': CONFIG.get('double_quote_italic', False),
            'single_quote_bold': CONFIG.get('single_quote_bold', False),
            'single_quote_italic': CONFIG.get('single_quote_italic', False),
            'bracket_bold': CONFIG.get('bracket_bold', False),
            'bracket_italic': CONFIG.get('bracket_italic', False),
            'square_bracket_bold': CONFIG.get('square_bracket_bold', False),
            'square_bracket_italic': CONFIG.get('square_bracket_italic', False),
            'square_bracket_1_bold': CONFIG.get('square_bracket_1_bold', False),
            'square_bracket_1_italic': CONFIG.get('square_bracket_1_italic', False),
            'hollow_bracket_bold': CONFIG.get('hollow_bracket_bold', False),
            'hollow_bracket_italic': CONFIG.get('hollow_bracket_italic', False),
            'book_bold': CONFIG.get('book_bold', False),
            'book_italic': CONFIG.get('book_italic', False),
            'indent_paragraph': CONFIG.get('indent_paragraph', True),
            # 连续配图画廊阈值（0 = 关闭），由配置页 gallery_min_images 驱动
            'gallery_min_images': CONFIG.get('gallery_min_images', 3),
        },
        current_page_words=sum(len(line) for line in current_lines),
        back_page=back_page,
        search_text=search_text,
        search_author=search_author,
        search_tag=search_tag,
        search_site=search_site,
        is_virtual_chapter=is_virtual_chapter,
        similar_novels=similar_novels
    )


#=================== 无缝翻页：上报真实阅读到的页码 ====================
@app.route('/api/report_reading_page', methods=['POST'])
def api_report_reading_page():
    """无缝翻页（AutoPager 式）用：用户真正读到某页时上报页码。

    预加载的页用 autoload=1 跳过写入，避免进度虚高；用户滚到哪页，
    前端就把那页的 page 报上来。只更新 page / timestamp，不动其它字段。
    """
    data = request.get_json(silent=True) or {}
    file_path = _resolve_novel_path((data.get('file_path') or '').strip())
    try:
        page = int(data.get('page') or 1)
    except (TypeError, ValueError):
        page = 1
    if page < 1:
        page = 1
    if not file_path:
        return jsonify({'success': False, 'message': '路径无效'}), 400

    file_key = file_path.replace('\\', '/')
    records = load_reading_records()
    record = records.get(file_key)
    if not isinstance(record, dict):
        # 还没有阅读记录（没经过正常翻页），忽略即可
        return jsonify({'success': True, 'updated': False})

    record['page'] = page
    record['timestamp'] = time.time()
    save_reading_records(records)
    return jsonify({'success': True, 'updated': True, 'page': page})


@app.route('/continue/<path:file_path>')
def continue_reading(file_path):
    import urllib.parse
    
    file_path = urllib.parse.unquote(file_path)
    print(f"🔍 继续阅读 - 原始路径: {file_path}")
    
    filename = os.path.basename(file_path)
    full_path = os.path.join(NOVEL_DIR, filename)
    
    records = load_reading_records()
    file_key = full_path.replace('\\', '/')
    
    if file_key in records:
        record = records[file_key]
        
        if record.get('is_virtual', False):
            if os.path.exists(full_path):
                detail_info = parse_novel_details(full_path)
                if detail_info['all_chapters']:
                    record['line_number'] = detail_info['all_chapters'][0]['line_number']
                    print(f"🔧 修复虚拟章节起始行: {record['line_number']}")
        
        url = url_for('read_chapter', 
                     file_path=filename,
                     line_number=record['line_number'])
        
        if 'page' in record and record['page'] > 1:
            url += f"?page={record['page']}"
            
        return redirect(url)
    else:
        return redirect(url_for('read_chapter', 
                               file_path=filename,
                               line_number=1))


@app.template_filter('timestamp_to_date')
def timestamp_to_date(timestamp):
    dt = datetime.fromtimestamp(timestamp)
    now = datetime.now()
    if dt.date() == now.date():
        return f"今天 {dt.strftime('%H:%M')}"
    elif (now - dt).days == 1:
        return f"昨天 {dt.strftime('%H:%M')}"
    else:
        return dt.strftime('%m-%d %H:%M')


@app.template_filter('truncate_tags')
def truncate_tags(tags_str, max_tags=3):
    if not tags_str or tags_str == '无':
        return '无'
    
    tags_list = tags_str.split(',')
    if len(tags_list) <= max_tags:
        return tags_str
    else:
        displayed_tags = ','.join(tags_list[:max_tags])
        return f"{displayed_tags}…"


_css_version_cache = {'value': 0, 'ts': 0}


def get_css_version():
    """静态资源版本号：static/css 与 static/js 下的最新 mtime。

    名字沿用 css_version（模板里已经在用），但范围覆盖到 JS ——
    改 reader-core.js 这类脚本同样必须换 URL，否则浏览器会按缓存跑旧代码。
    """
    now = time.time()
    if _css_version_cache['value'] and now - _css_version_cache['ts'] < 30:
        return _css_version_cache['value']
    latest = 0
    for sub in ('css', 'js'):
        for root, _dirs, files in os.walk(os.path.join(BASE_DIR, 'static', sub)):
            for name in files:
                if name.endswith(('.css', '.js')):
                    try:
                        latest = max(latest, int(os.path.getmtime(os.path.join(root, name))))
                    except OSError:
                        continue
    _css_version_cache['value'] = latest
    _css_version_cache['ts'] = now
    return latest


@app.context_processor
def inject_globals():
    # 让所有模板都能读到「最大标签显示数」配置，主页列表据此限制标签数量
    return {
        'max_tags_display': CONFIG.get('max_tags_display', 3),
        'css_version': get_css_version(),
    }


@app.route('/clear_records', methods=['POST'])
def clear_records():
    try:
        if os.path.exists(READING_RECORD_FILE):
            os.remove(READING_RECORD_FILE)
        logger.info("阅读记录已清空")
        return jsonify({'success': True, 'message': '阅读记录已清空'})
    except Exception as e:
        print(f"❌ 清除记录失败：{e}")
        return jsonify({'success': False, 'message': str(e)})


@app.route('/get_all_authors')
def get_all_authors():
    authors, _, _ = get_filter_options_cached()
    return jsonify({'authors': authors})


@app.route('/get_all_tags')
def get_all_tags():
    _, tags, _ = get_filter_options_cached()
    return jsonify({'tags': tags})


@app.route('/get_all_sites')
def get_all_sites():
    _, _, sites = get_filter_options_cached()
    return jsonify({'sites': sites})


@app.route('/get_first_authors')
def get_first_authors():
    authors, _, _ = get_filter_options_cached()
    return jsonify({'authors': authors[:100], 'total': len(authors)})


@app.route('/get_first_tags')
def get_first_tags():
    _, tags, _ = get_filter_options_cached()
    return jsonify({'tags': tags[:50], 'total': len(tags)})


@app.route('/get_first_sites')
def get_first_sites():
    _, _, sites = get_filter_options_cached()
    return jsonify({'sites': sites[:20], 'total': len(sites)})


@app.route('/clear_chapter_cache', methods=['POST'])
def clear_chapter_cache():
    global chapter_cache
    count = len(chapter_cache)
    chapter_cache.clear()
    save_cache()
    return jsonify({'success': True, 'status': 'success', 'cleared': count, 'message': f'已清除 {count} 个章节缓存'})


@app.route('/api/delete_record', methods=['POST'])
def delete_reading_record():
    data = request.get_json()
    file_path = data.get('file_path', '')
    
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})
    
    records = load_reading_records()
    file_key = file_path.replace('\\', '/')
    
    if file_key in records:
        del records[file_key]
        save_reading_records(records)
        print(f"🗑️ 用户删除了阅读记录: {file_path}")
        return jsonify({'success': True})
    
    return jsonify({'success': False, 'message': '记录不存在'})


# ==================== 标签管理 API ====================
@app.route('/api/tag/stats')
def api_tag_stats():
    tag_count = {}
    for novel in novel_data:
        if novel.get('tags') and novel['tags'] != '无':
            for tag in novel['tags'].split(','):
                tag = tag.strip()
                if tag:
                    tag_count[tag] = tag_count.get(tag, 0) + 1
    
    custom_tags = CONFIG.get('custom_tags', [])
    derived_rules = TAG_IMPLICATIONS
    
    return jsonify({
        'total_tags': len(tag_count),
        'used_tags': len([t for t in tag_count if tag_count[t] > 0]),
        'custom_tags': len(custom_tags),
        'derived_rules': len(derived_rules)
    })


@app.route('/api/tag/list')
def api_tag_list():
    tag_count = {}
    for novel in novel_data:
        if novel.get('tags') and novel['tags'] != '无':
            for tag in novel['tags'].split(','):
                tag = tag.strip()
                if tag:
                    tag_count[tag] = tag_count.get(tag, 0) + 1
    
    tags = [{'name': k, 'count': v} for k, v in sorted(tag_count.items(), key=lambda x: -x[1])]
    return jsonify(tags)


@app.route('/api/tag/derived-rules')
def api_tag_derived_rules():
    rules = []
    for source, derived_list in TAG_IMPLICATIONS.items():
        for derived in derived_list:
            rules.append({'source': source, 'derived': derived})
    return jsonify(rules)


@app.route('/api/tag/add', methods=['POST'])
def api_tag_add():
    data = request.get_json()
    tag = data.get('tag', '').strip()
    
    if not tag:
        return jsonify({'success': False, 'message': '标签名称不能为空'})
    
    if len(tag) > 20:
        return jsonify({'success': False, 'message': '标签名称不能超过20个字符'})
    
    custom_tags = CONFIG.get('custom_tags', [])
    if tag not in custom_tags:
        custom_tags.append(tag)
        CONFIG['custom_tags'] = custom_tags
        save_json_file(CONFIG_FILE, CONFIG)
    
    return jsonify({'success': True})


@app.route('/api/tag/edit', methods=['POST'])
def api_tag_edit():
    data = request.get_json()
    old_name = data.get('old_name', '').strip()
    new_name = data.get('new_name', '').strip()
    
    if not old_name or not new_name:
        return jsonify({'success': False, 'message': '标签名称不能为空'})
    
    count = 0
    for novel in novel_data:
        if novel.get('tags') and novel['tags'] != '无':
            tags = novel['tags'].split(',')
            if old_name in tags:
                tags = [new_name if t == old_name else t for t in tags]
                novel['tags'] = ','.join(tags)
                count += 1
    
    custom_tags = CONFIG.get('custom_tags', [])
    if old_name in custom_tags:
        custom_tags.remove(old_name)
        if new_name not in custom_tags:
            custom_tags.append(new_name)
        CONFIG['custom_tags'] = custom_tags
    
    save_cache()
    invalidate_filter_cache()
    save_json_file(CONFIG_FILE, CONFIG)
    
    return jsonify({'success': True, 'count': count})


@app.route('/api/tag/delete', methods=['POST'])
def api_tag_delete():
    data = request.get_json()
    tag = data.get('tag', '').strip()
    
    if not tag:
        return jsonify({'success': False, 'message': '标签名称不能为空'})
    
    count = 0
    for novel in novel_data:
        if novel.get('tags') and novel['tags'] != '无':
            tags = [t for t in novel['tags'].split(',') if t != tag]
            if len(tags) != len(novel['tags'].split(',')):
                novel['tags'] = ','.join(tags) if tags else '无'
                count += 1
    
    custom_tags = CONFIG.get('custom_tags', [])
    if tag in custom_tags:
        custom_tags.remove(tag)
        CONFIG['custom_tags'] = custom_tags
    
    save_cache()
    invalidate_filter_cache()
    save_json_file(CONFIG_FILE, CONFIG)
    
    return jsonify({'success': True, 'count': count})


@app.route('/api/tag/add-derived-rule', methods=['POST'])
def api_tag_add_derived_rule():
    data = request.get_json(silent=True) or {}
    source = str(data.get('source', '')).strip()
    derived = str(data.get('derived', '')).strip()

    if not source or not derived:
        return jsonify({'success': False, 'message': '请填写源标签和派生标签'})

    if source == derived:
        return jsonify({'success': False, 'message': '源标签和派生标签不能相同'})

    TAG_IMPLICATIONS.setdefault(source, [])
    if derived not in TAG_IMPLICATIONS[source]:
        TAG_IMPLICATIONS[source].append(derived)

    save_tag_rules_file()
    CONFIG['tag_implications'] = TAG_IMPLICATIONS
    save_json_file(CONFIG_FILE, CONFIG)
    return jsonify({'success': True})


@app.route('/api/tag/delete-derived-rule', methods=['POST'])
def api_tag_delete_derived_rule():
    data = request.get_json(silent=True) or {}
    try:
        index = int(data.get('index'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '索引无效'})

    rules = []
    for source, derived_list in TAG_IMPLICATIONS.items():
        for derived in derived_list:
            rules.append({'source': source, 'derived': derived})

    if not (0 <= index < len(rules)):
        return jsonify({'success': False, 'message': '规则不存在'})

    rule = rules[index]
    source = rule['source']
    derived = rule['derived']

    if source in TAG_IMPLICATIONS and derived in TAG_IMPLICATIONS[source]:
        TAG_IMPLICATIONS[source].remove(derived)
        if not TAG_IMPLICATIONS[source]:
            del TAG_IMPLICATIONS[source]

    save_tag_rules_file()
    CONFIG['tag_implications'] = TAG_IMPLICATIONS
    save_json_file(CONFIG_FILE, CONFIG)
    return jsonify({'success': True})


@app.route('/api/tag/export')
def api_tag_export():
    return jsonify({
        'custom_tags': CONFIG.get('custom_tags', []),
        'tag_implications': TAG_IMPLICATIONS
    })


@app.route('/api/tag/import', methods=['POST'])
def api_tag_import():
    data = request.get_json(silent=True) or {}
    global TAG_IMPLICATIONS

    if 'custom_tags' in data:
        CONFIG['custom_tags'] = data['custom_tags']

    if 'tag_implications' in data:
        TAG_IMPLICATIONS = data['tag_implications']
        CONFIG['tag_implications'] = TAG_IMPLICATIONS

    save_tag_rules_file()
    save_json_file(CONFIG_FILE, CONFIG)
    return jsonify({'success': True})


@app.route('/api/tag/reset', methods=['POST'])
def api_tag_reset():
    global TAG_IMPLICATIONS

    TAG_IMPLICATIONS = {
        '绿帽': ['NTR', '绿系'],
        'NTR': ['绿系'],
    }
    CONFIG['custom_tags'] = []
    CONFIG['tag_implications'] = TAG_IMPLICATIONS

    save_tag_rules_file()
    save_json_file(CONFIG_FILE, CONFIG)
    return jsonify({'success': True})


@app.route('/api/tag/reapply', methods=['POST'])
def api_tag_reapply():
    count = 0
    for novel in novel_data:
        file_path = novel.get('file_path')
        if file_path and os.path.exists(file_path):
            new_info = parse_file_content_fast(file_path)
            if new_info['tags'] != novel.get('tags'):
                novel['tags'] = new_info['tags']
                count += 1
    
    save_cache()
    invalidate_filter_cache()
    return jsonify({'success': True, 'count': count})


# ==================== 配置路由 ====================
@app.route('/config')
def config_page():
    return render_template('config.html', config=CONFIG)


@app.route('/tag_manager')
def tag_manager():
    return render_template('tag_manager.html')


@app.route('/config/save', methods=['POST'])
def save_config_api():
    try:
        new_config = request.get_json(silent=True) or {}
        if not isinstance(new_config, dict):
            return jsonify({'success': False, 'message': '配置格式不正确'})

        checks = [
            ('app_port', 1024, 65535, '端口号必须在 1024-65535 之间'),
            ('per_page', 20, 500, '每页数量必须在 20-500 之间'),
            ('words_per_page', 1000, 50000, '每页字数必须在 1000-50000 之间'),
            ('gallery_min_images', 0, 99, '配图画廊阈值必须在 0-99 之间（0 = 关闭）'),
        ]
        for key, low, high, message in checks:
            if key not in new_config:
                continue
            try:
                value = int(new_config[key])
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': f'{key} 必须是整数'})
            if not (low <= value <= high):
                return jsonify({'success': False, 'message': message})
            new_config[key] = value

        # 书名高亮词：必须是字符串数组，前端已按换行/逗号切好，这里再去空去重、限个数
        if 'title_highlight_words' in new_config:
            words = new_config['title_highlight_words']
            if not isinstance(words, list):
                return jsonify({'success': False, 'message': '书名高亮词必须是数组'})
            cleaned, seen = [], set()
            for w in words:
                w = str(w).strip()
                if not w or w in seen:
                    continue
                seen.add(w)
                cleaned.append(w)
            if len(cleaned) > 200:
                return jsonify({'success': False, 'message': '书名高亮词最多 200 个'})
            new_config['title_highlight_words'] = cleaned

        current_config = load_config()
        for key in new_config:
            if key not in ('tag_implications', 'tag_aliases'):
                current_config[key] = new_config[key]

        for key in ('app_port', 'per_page', 'words_per_page', 'gallery_min_images', 'max_file_size_mb',
                    'max_tags_display', 'scan_interval_hours', 'backup_interval_days',
                    'max_backups', 'preload_recent_count'):
            if key in current_config:
                try:
                    current_config[key] = int(current_config[key])
                except (TypeError, ValueError):
                    pass

        current_config = {**get_default_config(), **current_config}
        save_json_file(CONFIG_FILE, current_config)

        global CONFIG, NOVEL_DIR, PER_PAGE, WORDS_PER_PAGE
        CONFIG = current_config
        NOVEL_DIR = CONFIG.get('novel_dir', NOVEL_DIR)
        PER_PAGE = CONFIG.get('per_page', 100)
        WORDS_PER_PAGE = CONFIG.get('words_per_page', 8000)
        invalidate_filter_cache()
        logger.info("配置已保存")
        return jsonify({'success': True})

    except Exception as e:
        print(f"❌ 保存配置失败: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)})


@app.route('/config/reset', methods=['POST'])
def reset_config_api():
    global CONFIG, NOVEL_DIR, PER_PAGE, WORDS_PER_PAGE
    try:
        default_config = get_default_config()
        save_json_file(CONFIG_FILE, default_config)
        CONFIG = default_config
        NOVEL_DIR = CONFIG.get('novel_dir', NOVEL_DIR)
        PER_PAGE = CONFIG.get('per_page', 100)
        WORDS_PER_PAGE = CONFIG.get('words_per_page', 8000)
        invalidate_filter_cache()
        logger.info("配置已重置为默认值")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/tag/rules/edit')
def edit_tag_rules():
    content = load_json_file(TAG_RULES_FILE)
    content_str = json.dumps(content, ensure_ascii=False, indent=2)
    
    return render_template_string('''
        <!DOCTYPE html>
        <html>
        <head>
            <title>编辑标签规则</title>
            <meta charset="utf-8">
            <style>
                body { font-family: monospace; background: #1e1e1e; color: #d4d4d4; padding: 20px; }
                .container { max-width: 1200px; margin: 0 auto; }
                textarea { width: 100%; height: 70vh; background: #2d2d2d; color: #d4d4d4; 
                           border: 1px solid #555; padding: 15px; font-family: monospace; font-size: 14px; }
                button { padding: 10px 20px; margin-top: 10px; cursor: pointer; }
                .save-btn { background: #4caf50; color: white; border: none; border-radius: 4px; }
                .cancel-btn { background: #666; color: white; border: none; border-radius: 4px; }
                .info { background: #2d2d2d; padding: 10px; border-radius: 4px; margin-bottom: 10px; }
            </style>
            <script src="{{ url_for('static', filename='js/common.js') }}"></script>
        </head>
        <body>
            <div class="container">
                <h2>📝 编辑标签规则</h2>
                <div class="info">
                    💡 提示：修改后点击保存，然后点击"重载规则"生效<br>
                    📌 格式说明：implications 为派生规则，aliases 为别名映射
                </div>
                <textarea id="rulesContent">{{ content }}</textarea>
                <div>
                    <button class="save-btn" onclick="saveRules()">💾 保存</button>
                    <button class="cancel-btn" onclick="window.close()">❌ 关闭</button>
                </div>
            </div>
            <script>
                function saveRules() {
                    const content = document.getElementById('rulesContent').value;
                    fetch('/api/tag/rules/save', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ content: content })
                    })
                    .then(r => r.json())
                    .then(d => {
                        if (d.success) {
                            alert('保存成功！请点击"重载规则"生效');
                        } else {
                            alert('保存失败: ' + d.message);
                        }
                    });
                }
            </script>
        </body>
        </html>
    ''', content=content_str)


@app.route('/api/tag/rules/save', methods=['POST'])
def save_tag_rules():
    data = request.get_json()
    content = data.get('content', '')
    
    try:
        json.loads(content)
        save_json_file(TAG_RULES_FILE, json.loads(content))
        logger.info("标签规则已保存")
        return jsonify({'success': True})
    except json.JSONDecodeError as e:
        return jsonify({'success': False, 'message': f'JSON 格式错误: {e}'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/tag/rules/reload', methods=['POST'])
def reload_tag_rules():
    global TAG_IMPLICATIONS, TAG_ALIASES, TAG_KEYWORDS, tag_parse_cache

    try:
        rules = load_json_file(TAG_RULES_FILE, {})
        TAG_IMPLICATIONS = rules.get('implications', {}) or {}
        TAG_ALIASES = rules.get('aliases', {}) or {}
        TAG_KEYWORDS = [str(k) for k in rules.get('keywords', [])]
        refresh_tag_rule_caches()
        tag_parse_cache.clear()
        logger.info("标签规则已重载，已清空缓存")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/tag/rules/open')
def open_tag_rules_file():
    return jsonify({'path': TAG_RULES_FILE})


@app.route('/config/reload', methods=['POST'])
def reload_config_api():
    global CONFIG, NOVEL_DIR, PER_PAGE, WORDS_PER_PAGE
    try:
        CONFIG = load_config()
        NOVEL_DIR = CONFIG.get('novel_dir', NOVEL_DIR)
        PER_PAGE = CONFIG.get('per_page', 100)
        WORDS_PER_PAGE = CONFIG.get('words_per_page', 8000)
        print("✅ 配置已重载")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/tag/rules/get')
def get_tag_rules():
    return jsonify({
        'keywords': TAG_KEYWORDS,
        'aliases': TAG_ALIASES,
        'implications': TAG_IMPLICATIONS
    })


@app.route('/api/tag/keyword/add', methods=['POST'])
def add_keyword():
    data = request.get_json()
    keyword = data.get('keyword', '').strip()
    
    if not keyword:
        return jsonify({'success': False, 'message': '关键词不能为空'})
    
    if keyword in TAG_KEYWORDS:
        return jsonify({'success': False, 'message': '关键词已存在'})
    
    TAG_KEYWORDS.append(keyword)
    save_tag_rules_file()
    return jsonify({'success': True})


@app.route('/api/tag/keyword/delete', methods=['POST'])
def delete_keyword():
    data = request.get_json(silent=True) or {}
    try:
        index = int(data.get('index'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '索引无效'})

    if 0 <= index < len(TAG_KEYWORDS):
        TAG_KEYWORDS.pop(index)
        save_tag_rules_file()
        return jsonify({'success': True})

    return jsonify({'success': False, 'message': '索引无效'})


def save_tag_rules_file():
    rules = {
        'keywords': TAG_KEYWORDS,
        'aliases': TAG_ALIASES,
        'implications': TAG_IMPLICATIONS
    }
    # 注：关键词基准密度表独立存在 data/tag_base_density.json，
    # 这里只写 keywords/aliases/implications 三个字段，不会影响它。
    save_json_file(TAG_RULES_FILE, rules)
    refresh_tag_rule_caches()


@app.route('/api/tag/keyword/edit', methods=['POST'])
def edit_keyword():
    data = request.get_json(silent=True) or {}
    try:
        index = int(data.get('index'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '索引无效'})

    keyword = str(data.get('keyword', '')).strip()
    if not keyword:
        return jsonify({'success': False, 'message': '关键词不能为空'})

    if 0 <= index < len(TAG_KEYWORDS):
        TAG_KEYWORDS[index] = keyword
        save_tag_rules_file()
        return jsonify({'success': True})

    return jsonify({'success': False, 'message': '索引无效'})


@app.route('/api/tag/alias/add', methods=['POST'])
def add_alias():
    data = request.get_json()
    main = data.get('main', '').strip()
    aliases = data.get('aliases', [])
    
    if not main:
        return jsonify({'success': False, 'message': '主标签不能为空'})
    
    aliases = [a.strip() for a in aliases if a.strip()]
    TAG_ALIASES[main] = aliases
    save_tag_rules_file()
    return jsonify({'success': True})


@app.route('/api/tag/alias/edit', methods=['POST'])
def edit_alias():
    data = request.get_json()
    old_main = data.get('old_main', '').strip()
    new_main = data.get('new_main', '').strip()
    aliases = data.get('aliases', [])
    
    if not old_main or not new_main:
        return jsonify({'success': False, 'message': '标签名称不能为空'})
    
    if old_main in TAG_ALIASES:
        del TAG_ALIASES[old_main]
    
    if aliases:
        TAG_ALIASES[new_main] = [a.strip() for a in aliases if a.strip()]
    else:
        TAG_ALIASES[new_main] = []
    
    save_tag_rules_file()
    return jsonify({'success': True})


@app.route('/api/tag/alias/delete', methods=['POST'])
def delete_alias():
    data = request.get_json()
    main = data.get('main', '').strip()
    
    if main in TAG_ALIASES:
        del TAG_ALIASES[main]
        save_tag_rules_file()
        return jsonify({'success': True})
    
    return jsonify({'success': False, 'message': '别名不存在'})


@app.route('/api/tag/alias/update', methods=['POST'])
def update_alias():
    data = request.get_json()
    main_tag = data.get('main_tag', '').strip()
    aliases_str = data.get('aliases', '').strip()
    
    if not main_tag:
        return jsonify({'success': False, 'message': '主标签不能为空'})
    
    if not aliases_str:
        return jsonify({'success': False, 'message': '别名不能为空'})
    
    aliases_list = re.split(r'[ ,，]+', aliases_str)
    aliases_list = [a.strip() for a in aliases_list if a.strip()]
    
    if not aliases_list:
        return jsonify({'success': False, 'message': '别名不能为空'})
    
    global TAG_ALIASES
    TAG_ALIASES[main_tag] = aliases_list
    save_tag_rules_file()
    return jsonify({'success': True})


@app.route('/api/tag/rule/add', methods=['POST'])
def add_derived_rule():
    data = request.get_json()
    source = data.get('source', '').strip()
    derived_list = data.get('derived', [])
    
    if not source:
        return jsonify({'success': False, 'message': '源标签不能为空'})
    
    derived_list = [d.strip() for d in derived_list if d.strip()]
    
    if source not in TAG_IMPLICATIONS:
        TAG_IMPLICATIONS[source] = []
    
    for derived in derived_list:
        if derived not in TAG_IMPLICATIONS[source]:
            TAG_IMPLICATIONS[source].append(derived)
    
    save_tag_rules_file()
    return jsonify({'success': True})


@app.route('/api/tag/rule/delete', methods=['POST'])
def delete_derived_rule():
    data = request.get_json(silent=True) or {}
    source = str(data.get('source', '')).strip()
    derived = str(data.get('derived', '')).strip()

    if source and derived:
        if source in TAG_IMPLICATIONS and derived in TAG_IMPLICATIONS[source]:
            TAG_IMPLICATIONS[source].remove(derived)
            if not TAG_IMPLICATIONS[source]:
                del TAG_IMPLICATIONS[source]
            save_tag_rules_file()
            return jsonify({'success': True})
        return jsonify({'success': False, 'message': '规则不存在'})

    try:
        index = int(data.get('index'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '索引无效'})

    rules = []
    for src, derived_list in TAG_IMPLICATIONS.items():
        for d in derived_list:
            rules.append({'source': src, 'derived': d})

    if 0 <= index < len(rules):
        rule = rules[index]
        src = rule['source']
        d = rule['derived']

        if src in TAG_IMPLICATIONS and d in TAG_IMPLICATIONS[src]:
            TAG_IMPLICATIONS[src].remove(d)
            if not TAG_IMPLICATIONS[src]:
                del TAG_IMPLICATIONS[src]

        save_tag_rules_file()
        return jsonify({'success': True})

    return jsonify({'success': False, 'message': '规则不存在'})


@app.route('/api/tag/rules/preview')
def preview_tag_rules():
    return jsonify({
        'keywords': TAG_KEYWORDS[:20],
        'keyword_total': len(TAG_KEYWORDS),
        'aliases': TAG_ALIASES,
        'implications': TAG_IMPLICATIONS
    })


@app.route('/config/get')
def get_config_api():
    return jsonify(CONFIG)


@app.route('/config/save_sort', methods=['POST'])
def save_sort_preference():
    try:
        data = request.get_json()
        sort_by = data.get('sort_by', 'title')
        sort_order = data.get('sort_order', 'asc')
        
        CONFIG['default_sort_by'] = sort_by
        CONFIG['default_sort_order'] = sort_order
        save_json_file(CONFIG_FILE, CONFIG)

        logger.info(f"排序偏好已保存: {sort_by} {sort_order}")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

# ==================== 详情/阅读页文件失效提示 ====================
def render_missing_page(file_path, reason):
    """渲染友好的文件失效提示页（模块级，多处可调用）"""
    reasons = {
        'deleted': {
            'title': '文件不存在或已被删除',
            'desc': '这本书的文件可能已被移除、重命名或移动了位置。<br>'
                    '如果文件确实还在，请点击下方按钮重新扫描目录以更新缓存。',
            'class': 'deleted',
            'text': '❌ 文件未找到'
        },
        'modified': {
            'title': '文件已更新',
            'desc': '这本书的文件已被修改，当前缓存数据已过期。<br>'
                    '请执行一次扫描以更新最新内容，然后重新打开。',
            'class': 'modified',
            'text': '⚠️ 缓存已过期'
        },
        'error': {
            'title': '文件读取失败',
            'desc': '读取文件时发生错误，可能是权限问题或文件损坏。<br>'
                    '请检查文件后重试，或执行扫描刷新缓存。',
            'class': 'error',
            'text': '⚠️ 读取异常'
        }
    }
    info = reasons.get(reason, reasons['error'])
    return render_template(
        'novel_missing.html',
        title=os.path.basename(file_path),
        file_path=file_path,
        page_title=info['title'],
        page_desc=info['desc'],
        reason_class=info['class'],
        reason_text=info['text'],
        back_url=url_for('index'),
        is_admin=False   # 🔥 桌面版没有管理员概念
    ), 404

# ===================== 日志 =====================
@app.route('/logs')
def view_logs():
    log_file = LOG_FILE
    
    log_content = ''
    total_lines = 0
    file_size = '0 KB'
    display_lines = 0
    error_message = None
    
    if os.path.exists(log_file):
        try:
            size_bytes = os.path.getsize(log_file)
            if size_bytes < 1024:
                file_size = f'{size_bytes} B'
            elif size_bytes < 1024 * 1024:
                file_size = f'{size_bytes / 1024:.2f} KB'
            else:
                file_size = f'{size_bytes / 1024 / 1024:.2f} MB'
            
            with open(log_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                total_lines = len(lines)
                last_lines = lines[-500:] if len(lines) > 500 else lines
                display_lines = len(last_lines)
                log_content = ''.join(reversed(last_lines))
                
        except Exception as e:
            error_message = f'读取日志文件失败: {str(e)}'
    else:
        error_message = f'日志文件不存在: {log_file}\n请确保程序已运行过'
    
    return render_template('logs.html',
        log_content=log_content,
        log_file=log_file,
        file_size=file_size,
        total_lines=total_lines,
        display_lines=display_lines,
        error_message=error_message,
        auto_refresh=False
    )


@app.route('/logs/download')
def download_logs():
    if os.path.exists(LOG_FILE):
        return send_file(
            LOG_FILE,
            as_attachment=True,
            download_name=f'novel_manager_{datetime.now().strftime("%Y%m%d_%H%M%S")}.log',
            mimetype='text/plain'
        )
    else:
        return "日志文件不存在", 404


@app.route('/clear_logs', methods=['POST'])
def clear_logs():
    try:
        if os.path.exists(LOG_FILE):
            backup_file = LOG_FILE + '.bak'
            import shutil
            shutil.copy2(LOG_FILE, backup_file)
            print(f"📦 已备份日志到: {backup_file}")
        
        with open(LOG_FILE, 'w', encoding='utf-8') as f:
            f.write(f"日志已清空 - {datetime.now()}\n")
            f.write(f"清空时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 50 + "\n")
        
        return jsonify({'success': True, 'message': '日志已清空'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/tag/rules/import', methods=['POST'])
def import_tag_rules():
    try:
        rules = request.get_json()
        
        if 'keywords' in rules:
            global TAG_KEYWORDS
            TAG_KEYWORDS = rules['keywords']
        if 'aliases' in rules:
            global TAG_ALIASES
            TAG_ALIASES = rules['aliases']
        if 'implications' in rules:
            global TAG_IMPLICATIONS
            TAG_IMPLICATIONS = rules['implications']
        
        save_tag_rules_file()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


# ===================== 本地图片/视频/音频 API =====================
IMAGE_MEDIA_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg'}
VIDEO_MEDIA_EXTENSIONS = {'.mp4', '.webm', '.mov', '.avi', '.mkv', '.flv', '.wmv'}
AUDIO_MEDIA_EXTENSIONS = {'.mp3', '.m4a', '.wav', '.flac', '.aac', '.ogg', '.wma', '.opus'}


def _serve_local_media(folder, name, extensions):
    """安全地提供小说目录内的本地媒体文件。"""
    if not folder or not name:
        return '', 400
    try:
        folder = os.path.realpath(str(folder))
        if not is_path_within(NOVEL_DIR, folder):
            return '', 403

        name = safe_basename(name)
        candidates = []
        _, name_ext = os.path.splitext(name)
        if name_ext.lower() in extensions:
            candidates.append(name)
        for ext in extensions:
            candidates.append(name + ext)

        seen = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            file_path = safe_join(folder, candidate)
            if os.path.isfile(file_path):
                mime = mimetypes.guess_type(file_path)[0] or 'application/octet-stream'
                return send_file(file_path, mimetype=mime, conditional=True)
    except (OSError, TypeError, ValueError):
        return '', 403
    return '', 404


@app.route('/api/check_image_folder', methods=['POST'])
def check_image_folder():
    data = request.get_json(silent=True) or {}
    folders = data.get('folders', [])
    if not isinstance(folders, list):
        folders = []

    for folder in folders:
        try:
            folder = os.path.realpath(str(folder))
        except (TypeError, ValueError):
            continue
        if is_path_within(NOVEL_DIR, folder) and os.path.isdir(folder):
            return jsonify({'exists': True, 'path': folder})

    return jsonify({'exists': False, 'path': None})


@app.route('/api/local_image')
def serve_local_image():
    return _serve_local_media(
        request.args.get('folder', ''),
        request.args.get('name', ''),
        IMAGE_MEDIA_EXTENSIONS
    )


@app.route('/api/list_image_folder', methods=['POST'])
def list_image_folder():
    data = request.get_json(silent=True) or {}
    folder = data.get('folder', '')
    try:
        folder = os.path.realpath(str(folder))
    except (TypeError, ValueError):
        return jsonify({'files': []})

    if not is_path_within(NOVEL_DIR, folder) or not os.path.isdir(folder):
        return jsonify({'files': []})

    files = []
    for f in os.listdir(folder):
        ext = os.path.splitext(f)[1].lower()
        if ext in IMAGE_MEDIA_EXTENSIONS:
            files.append(f)
    return jsonify({'files': files})


@app.route('/api/open_folder', methods=['POST'])
def open_folder():
    data = request.get_json(silent=True) or {}
    path = data.get('path', '')
    try:
        path = os.path.realpath(str(path))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '路径不合法'})

    if not is_path_within(NOVEL_DIR, path) or not os.path.exists(path):
        return jsonify({'success': False, 'message': '文件夹不存在或不可访问'})

    try:
        if sys.platform == 'win32':
            os.startfile(path)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', path])
        else:
            subprocess.Popen(['xdg-open', path])
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/local_video')
def serve_local_video():
    return _serve_local_media(
        request.args.get('folder', ''),
        request.args.get('name', ''),
        VIDEO_MEDIA_EXTENSIONS
    )


@app.route('/api/novel_cover/<path:name>')
def serve_novel_cover(name):
    """小说目录 covers/ 下的手动封面：只放行「书名 stem + 已知图片扩展名」
    （2026-12-08 同步自 Docker 版），杜绝路径穿越"""
    stem, ext = os.path.splitext(name)
    if (not stem) or ext.lower() not in _MANUAL_COVER_EXTS:
        return '', 404
    return send_from_directory(os.path.join(NOVEL_DIR, 'covers'), stem + ext,
                               conditional=True, max_age=604800)


@app.route('/api/local_audio')
def serve_local_audio():
    return _serve_local_media(
        request.args.get('folder', ''),
        request.args.get('name', ''),
        AUDIO_MEDIA_EXTENSIONS
    )


# ==================== 媒体检测功能 ====================
def detect_media_issues(file_path, media_type='all'):
    result = {
        'has_issues': False,
        'missing_in_txt': [],
        'extra_markers': [],
        'duplicate_markers': [],
        'media_files': [],
        'markers': []
    }
    
    if not os.path.exists(file_path):
        return result
    
    filename = os.path.basename(file_path)
    image_folder = get_image_folder_for_novel(filename)

    # ⚠️ 即使没有配图文件夹也要往下走：文本里有 [audio:]/[img:] 等标识
    # 但文件夹不存在（或文件夹里没有对应文件）本身就是问题，直接 return 会漏报。

    media_config = {
        'image': {
            'extensions': {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.svg'},
            'patterns': [r'\[img:([^\]]+)\]', r'\[图:([^\]]+)\]', r'\[image:([^\]]+)\]'],
            'display_name': '图片'
        },
        'video': {
            'extensions': {'.mp4', '.webm', '.mov', '.avi', '.mkv', '.flv', '.wmv'},
            'patterns': [r'\[video:([^\]]+)\]', r'\[vid:([^\]]+)\]', r'\[视频:([^\]]+)\]'],
            'display_name': '视频'
        },
        'audio': {
            'extensions': {'.mp3', '.m4a', '.wav', '.flac', '.aac', '.ogg', '.wma', '.opus'},
            'patterns': [r'\[audio:([^\]]+)\]', r'\[aud:([^\]]+)\]', r'\[音乐:([^\]]+)\]', r'\[音频:([^\]]+)\]'],
            'display_name': '音频'
        }
    }

    if media_type != 'all' and media_type in media_config:
        media_config = {media_type: media_config[media_type]}

    try:
        content = read_file_with_encoding(file_path)
    except Exception as e:
        print(f"⚠️ 读取文件失败 {file_path}: {e}")
        return result

    for mtype, config in media_config.items():
        media_files = []
        if image_folder and os.path.isdir(image_folder):
            for f in os.listdir(image_folder):
                ext = os.path.splitext(f)[1].lower()
                if ext in config['extensions']:
                    name_without_ext = os.path.splitext(f)[0]
                    media_files.append({
                        'filename': f,
                        'number': name_without_ext,
                        'path': os.path.join(image_folder, f)
                    })

        media_numbers = {f['number'] for f in media_files}
        
        markers_raw = []
        markers_normalized = []
        for pattern in config['patterns']:
            matches = re.findall(pattern, content)
            for match in matches:
                match_stripped = match.strip()
                markers_raw.append(match_stripped)
                parts = match_stripped.strip().split()
                number = parts[0].strip() if parts else match_stripped
                markers_normalized.append(number)
        
        marker_set = set(markers_normalized)
        
        for f in media_files:
            if f['number'] not in marker_set:
                result['missing_in_txt'].append((mtype, f))
        
        seen_extra = set()
        for i, norm_marker in enumerate(markers_normalized):
            if norm_marker not in media_numbers and markers_raw[i] not in seen_extra:
                seen_extra.add(markers_raw[i])
                result['extra_markers'].append((mtype, markers_raw[i]))
        
        seen = {}
        for norm_marker in markers_normalized:
            seen[norm_marker] = seen.get(norm_marker, 0) + 1
        
        for norm_marker, count in seen.items():
            if count > 1:
                example = next((m for i, m in enumerate(markers_raw) if markers_normalized[i] == norm_marker), norm_marker)
                result['duplicate_markers'].append((mtype, {
                    'normalized': norm_marker,
                    'raw': example,
                    'count': count
                }))
        
        if result['missing_in_txt'] or result['extra_markers'] or result['duplicate_markers']:
            result['has_issues'] = True
        
        result['media_files'].extend([(mtype, f) for f in media_files])
        result['markers'].extend([(mtype, m) for m in markers_raw])
    
    return result

#==================== 媒体检测 API ====================
@app.route('/api/media/detect', methods=['POST'])
def api_media_detect():
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    media_type = data.get('media_type', 'all')

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    # 🔥 兼容"孤立配图文件夹"：直接返回缺少 TXT 的提示
    if os.path.isdir(file_path) and is_path_within(NOVEL_DIR, file_path):
        media_exts = (IMAGE_MEDIA_EXTENSIONS | VIDEO_MEDIA_EXTENSIONS | AUDIO_MEDIA_EXTENSIONS)
        media_files = []
        try:
            for f in os.listdir(file_path):
                if os.path.splitext(f)[1].lower() in media_exts:
                    media_files.append(f)
        except OSError:
            pass
        return jsonify({
            'success': True,
            'has_issues': True,
            'missing_txt': True,
            'missing': [],
            'extra': [],
            'duplicate': [],
            'media_files_count': len(media_files),
            'markers_count': 0,
            'message': '该配图文件夹缺少对应的 TXT 文件',
        })

    filename = os.path.basename(file_path)
    full_path = os.path.join(NOVEL_DIR, filename)

    if not os.path.exists(full_path):
        return jsonify({'success': False, 'message': '文件不存在'})

    result = detect_media_issues(full_path, media_type)
    logger.info(
        f"媒体检测 {os.path.basename(full_path)}: "
        f"缺失={len(result.get('missing_in_txt', []))}, "
        f"多余={len(result.get('extra_markers', []))}, "
        f"重复={len(result.get('duplicate_markers', []))}"
    )

    missing_list = []
    for mtype, f in result.get('missing_in_txt', []):
        missing_list.append({
            'type': mtype,
            'filename': f['filename'],
            'number': f['number'],
        })

    extra_list = []
    for mtype, m in result.get('extra_markers', []):
        extra_list.append({'type': mtype, 'marker': m})

    duplicate_list = []
    for mtype, d in result.get('duplicate_markers', []):
        duplicate_list.append({
            'type': mtype,
            'marker': d['raw'],
            'count': d['count'],
        })

    return jsonify({
        'success': True,
        'has_issues': result['has_issues'],
        'missing_txt': False,
        'missing': missing_list,
        'extra': extra_list,
        'duplicate': duplicate_list,
        'media_files_count': len(result['media_files']),
        'markers_count': len(result['markers']),
    })

#==================== 扫描所有小说媒体问题 ====================
def run_media_scan_all_task(task_id, media_type):
    """后台执行全量媒体标记检测（含孤立配图文件夹、命名不规范的配图文件夹）。"""
    lock = _CrossProcessLock(TXT_HEALTH_SCAN_LOCK_FILE)
    if not lock.acquire():
        finish_background_task(task_id, error="另一项全库检测正在进行中，请等它完成后再试")
        return
    try:
        ignore_list = load_media_ignore_list()
        ignore_keys = {_media_path_key(item.get('file_path')) for item in ignore_list}

        # ===== 0) 先扫「命名不规范」的配图文件夹 =====
        # 这类目录里有媒体文件，但名字不是 *_images / *_配图，
        # 系统识别不到 → 配图直接丢失，且不会出现在孤立目录里。
        misnamed_results = []
        misnamed_ignored = 0
        for item in find_misnamed_media_folders():
            if _media_path_key(item['folder']) in ignore_keys:
                misnamed_ignored += 1
                continue
            misnamed_results.append({
                'title': item['folder_name'],
                'file_path': item['folder'],
                'img_folder': item['folder'],
                'error': 'misnamed',
                'message': item['reason'],
                'suggestion': item.get('suggestion'),
                'media_count': item.get('media_count', 0),
                'missing': 0,
                'extra': 0,
                'duplicate': 0,
                'missing_detail': [],
                'extra_detail': [],
                'duplicate_detail': [],
            })

        # ===== 1) 再扫孤立配图文件夹（有配图但无 TXT）=====
        orphans = find_orphan_media_folders()
        orphan_results = []
        orphan_ignored = 0
        for orphan in orphans:
            if _media_path_key(orphan['folder']) in ignore_keys:
                orphan_ignored += 1
                continue
            orphan_results.append({
                'title': f"{orphan['base_name']} (缺少TXT)",
                'file_path': orphan['folder'],
                'img_folder': orphan['folder'],
                'error': 'missing_txt',
                'missing': 0,
                'extra': 0,
                'duplicate': 0,
                'missing_detail': [],
                'extra_detail': [],
                'duplicate_detail': [],
            })

        # ===== 1.5) 封面库检测（covers/，2026-12-08）=====
        # 只检测「多余封面」：covers/ 里有图但找不到同名 TXT（改名/删书残留）。
        # 有书没图不报——大部分书本来就没有封面，报了全是噪音。
        cover_results = []
        cover_ignored = 0
        covers_dir = os.path.join(NOVEL_DIR, 'covers')
        cover_exts = ('.jpg', '.jpeg', '.png', '.webp', '.gif')
        cover_stems = {}
        try:
            if os.path.isdir(covers_dir):
                for f in os.listdir(covers_dir):
                    stem, ext = os.path.splitext(f)
                    if ext.lower() in cover_exts:
                        cover_stems[stem.lower()] = os.path.join(covers_dir, f)
        except OSError as e:
            logger.warning(f"读取封面库失败（已跳过）: {covers_dir}: {e}")

        # 封面归属必须用「磁盘实时 TXT 列表」判断，不能用可能滞后的 novel_data：
        # 新加 / 刚改名的 TXT 在下次扫描进缓存前，novel_data 里还没有它，
        # covers/ 里的同名图就会被误报成"多余封面"（与 find_orphan_media_folders 一致）。
        # 例：从贤妻良母开始，我是怎么沦为奴隶的【完】.txt 刚加入、尚未扫描时，
        #     其封面 从贤妻良母开始，我是怎么沦为奴隶的.webp 会被误报。
        txt_stems = {}
        try:
            for f in os.listdir(NOVEL_DIR):
                if f.lower().endswith('.txt'):
                    txt_stems.setdefault(os.path.splitext(f)[0].lower(), True)
        except OSError as e:
            logger.warning(f"读取小说目录失败，封面检测可能误报: {e}")
        # novel_data 作为补充：兼容扫描子目录 / 路径非常规的情况
        for n in novel_data:
            fp = n.get('file_path') or ''
            if fp and os.path.splitext(fp)[1].lower() == '.txt':
                txt_stems.setdefault(
                    os.path.splitext(os.path.basename(fp))[0].lower(), True)

        # 归属索引整库建一次（原实现每张封面都重算全部书名候选名，见 _cover_attr_index）
        cover_attr_index = _cover_attr_index(txt_stems) if cover_stems else None

        for stem, img_path in cover_stems.items():
            if stem in txt_stems:
                continue
            # 前缀归属判定（2026-12-13，与 _find_manual_cover 同一规则）：
            # 公共前缀 ≥3，或 ≥2 且一方剩余部分是纯装饰标记
            # （《占巢【1-9完】》→《占巢.webp》成立）——不算删书残留。
            if _cover_belongs_to_txt(stem, cover_attr_index):
                continue
            if _media_path_key(img_path) in ignore_keys:
                cover_ignored += 1
                continue
            cover_results.append({
                'title': os.path.basename(img_path),
                'file_path': img_path,
                'img_folder': covers_dir,
                'error': 'extra_cover',
                'message': 'covers/ 里有这张图，但找不到同名 TXT（改名或删书残留）',
                'suggestion': '删除该图，或改名对齐书名',
                'missing': 0,
                'extra': 0,
                'duplicate': 0,
                'missing_detail': [],
                'extra_detail': [],
                'duplicate_detail': [],
            })

        # ===== 2) 再扫有 TXT 的小说 =====
        novels = [
            n for n in list(novel_data)
            if n.get('file_path') and os.path.exists(n.get('file_path'))
        ]

        total = len(novels) + len(orphans) + len(misnamed_results) + len(cover_results)
        scanned = len(orphans) + len(misnamed_results) + len(cover_results)  # 这三类已"检查完"
        _parts = []
        if misnamed_results:
            _parts.append(f'{len(misnamed_results)} 个命名不规范')
        if orphan_results:
            _parts.append(f'{len(orphan_results)} 个缺少TXT')
        if cover_results:
            _parts.append(f'{len(cover_results)} 个封面问题')
        update_background_task(
            task_id, total=total, current=scanned,
            message=(f'发现 {"，".join(_parts)} 的配图文件夹，开始检测小说...'
                     if _parts else '正在检测媒体标记...')
        )

        results = list(misnamed_results) + list(orphan_results) + list(cover_results)
        processed = 0
        ignored_count = orphan_ignored + misnamed_ignored + cover_ignored

        for novel in novels:
            file_path = novel.get('file_path')
            real_key = _media_path_key(file_path)

            if real_key in ignore_keys:
                ignored_count += 1
                scanned += 1
                update_background_task(
                    task_id, current=scanned,
                    message=f'已忽略：{os.path.basename(file_path)[:30]}'
                )
                continue

            result = detect_media_issues(file_path, media_type)
            if result['has_issues']:
                results.append({
                    'title': novel.get('title', os.path.basename(file_path)),
                    'file_path': file_path,
                    'missing': len(result.get('missing_in_txt', [])),
                    'extra': len(result.get('extra_markers', [])),
                    'duplicate': len(result.get('duplicate_markers', [])),
                    'missing_detail': result.get('missing_in_txt', []),
                    'extra_detail': result.get('extra_markers', []),
                    'duplicate_detail': result.get('duplicate_markers', []),
                })

            processed += 1
            scanned += 1
            update_background_task(
                task_id, current=scanned,
                message=f'检测中：{os.path.basename(file_path)[:30]}'
            )

        # 命名不规范 / 缺TXT / 封面问题的排最前面，其余按问题数倒序
        _order = {'misnamed': 0, 'missing_txt': 1, 'extra_cover': 2}
        results.sort(key=lambda x: (
            _order.get(x.get('error'), 4),
            -(x['missing'] + x['extra'] + x['duplicate'])
        ))

        finish_background_task(task_id, result={
            'success': True,
            'total_checked': processed,
            'ignored_count': ignored_count,
            'problem_count': len(results),
            'orphan_count': len(orphan_results),
            'misnamed_count': len(misnamed_results),
            'cover_extra_count': sum(1 for r in results if r.get('error') == 'extra_cover'),
            'results': results,
        })
        logger.info(
            f"媒体检测完成 - 检查 {processed} 本, 命名不规范 {len(misnamed_results)} 个, "
            f"忽略 {ignored_count}, 发现问题 {len(results)} 处"
        )
    except Exception as e:
        traceback.print_exc()
        finish_background_task(task_id, error=e)
    finally:
        lock.release()


@app.route('/api/media/scan_all', methods=['POST'])
def api_media_scan_all():
    existing = find_running_detection_task()
    if existing:
        return jsonify({
            'success': False, 'duplicate': True, 'task_id': existing,
            'message': '另一项全库检测正在进行中，请等它完成后再试',
        })
    data = request.get_json(silent=True) or {}
    media_type = data.get('media_type', 'all')
    if media_type not in ('all', 'image', 'video', 'audio'):
        media_type = 'all'

    task_id = create_background_task('media_scan_all', message='准备扫描媒体标记...')
    threading.Thread(
        target=run_media_scan_all_task,
        args=(task_id, media_type),
        daemon=True
    ).start()
    return jsonify({'success': True, 'task_id': task_id})


@app.route('/api/task/<task_id>/progress')
def api_task_progress(task_id):
    task = get_background_task(task_id)
    if not task:
        return jsonify({'success': False, 'message': '任务不存在'}), 404

    total = task.get('total') or 0
    current = task.get('current') or 0
    progress = int(current / total * 100) if total else 0
    return jsonify({
        'success': True,
        'task_id': task_id,
        'status': task.get('status'),
        'current': current,
        'total': total,
        'progress': progress,
        'message': task.get('message', '')
    })


@app.route('/api/task/<task_id>/result')
def api_task_result(task_id):
    task = get_background_task(task_id)
    if not task:
        return jsonify({'success': False, 'message': '任务不存在'}), 404
    if task.get('status') == 'running':
        return jsonify({'success': False, 'message': '任务尚未完成'}), 409
    if task.get('status') == 'error':
        return jsonify({'success': False, 'message': task.get('error') or '任务失败'}), 500

    result = task.get('result') or {}
    result.setdefault('success', True)
    return jsonify(result)


#==================== 获取配图文件夹 ====================
@app.route('/api/media/get_folder', methods=['POST'])
def api_media_get_folder():
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    # 🔥 如果本身就是文件夹（孤立配图场景），直接返回
    if os.path.isdir(file_path) and is_path_within(NOVEL_DIR, file_path):
        return jsonify({'success': True, 'folder': os.path.realpath(file_path)})

    filename = os.path.basename(file_path)
    folder = get_image_folder_for_novel(filename)

    if folder and os.path.exists(folder):
        return jsonify({'success': True, 'folder': folder})
    return jsonify({'success': False, 'message': '配图文件夹不存在'})

#==================== 打开配图文件夹 ====================
@app.route('/api/media/open_folder', methods=['POST'])
def api_media_open_folder():
    data = request.get_json(silent=True) or {}
    folder = data.get('folder', '')
    try:
        folder = os.path.realpath(str(folder))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': '路径不合法'})

    if not is_path_within(NOVEL_DIR, folder) or not os.path.isdir(folder):
        return jsonify({'success': False, 'message': '文件夹不存在或不可访问'})

    try:
        if sys.platform == 'win32':
            os.startfile(folder)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', folder])
        else:
            subprocess.Popen(['xdg-open', folder])
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/checkup')
def checkup_page():
    """书库体检中心：统一入口页（四标签 iframe 嵌入各检测页）。"""
    return render_template('checkup.html', css_version=int(time.time()))


@app.route('/media_detect')
def media_detect_page():
    return render_template('media_detect.html', novel_data=novel_data)

# ==================== 媒体检测忽略列表 ====================
MEDIA_IGNORE_FILE = os.path.join(DATA_DIR, 'media_ignore.json')


def _media_path_key(path):
    """归一化路径，用于忽略列表比对（兼容大小写、分隔符、相对路径）。"""
    try:
        return os.path.normcase(os.path.realpath(str(path or '')))
    except (TypeError, ValueError):
        return str(path or '')


def find_orphan_media_folders():
    """查找有配图文件夹但缺少对应 TXT 的孤立文件夹。

    只返回真正含有媒体文件的文件夹，避免噪音。
    """
    orphans = []
    if not os.path.isdir(NOVEL_DIR):
        return orphans

    # 已存在的 TXT 基名集合（小写，不含扩展名）
    txt_basenames = set()
    try:
        for f in os.listdir(NOVEL_DIR):
            if f.lower().endswith('.txt'):
                txt_basenames.add(os.path.splitext(f)[0].lower())
    except OSError as e:
        logger.warning(f"读取小说目录失败，无法检测孤立配图文件夹: {e}")
        return orphans

    media_exts = (IMAGE_MEDIA_EXTENSIONS | VIDEO_MEDIA_EXTENSIONS | AUDIO_MEDIA_EXTENSIONS)

    try:
        entries = os.listdir(NOVEL_DIR)
    except OSError as e:
        logger.warning(f"读取小说目录失败: {e}")
        return orphans

    for entry in entries:
        full = os.path.join(NOVEL_DIR, entry)
        if not os.path.isdir(full):
            continue

        base = None
        if entry.endswith('_images'):
            base = entry[:-len('_images')]
        elif entry.endswith('_配图'):
            base = entry[:-len('_配图')]
        else:
            continue

        if not base:
            continue
        if base.lower() in txt_basenames:
            continue

        # 检查文件夹里是否真的有媒体文件（递归，配图常按章节分子目录）
        has_media = False
        media_files = []
        try:
            for root, dirs, files in os.walk(full):
                if root.rstrip(os.sep).count(os.sep) - full.rstrip(os.sep).count(os.sep) >= 3:
                    dirs[:] = []
                for f in files:
                    if f.startswith('.'):
                        continue
                    if os.path.splitext(f)[1].lower() in media_exts:
                        has_media = True
                        media_files.append(f)
        except OSError:
            continue

        if has_media:
            orphans.append({
                'folder': full,
                'folder_name': entry,
                'base_name': base,
                'media_count': len(media_files),
            })

    return orphans


def find_misnamed_media_folders():
    """查找「命名不规范」的配图文件夹 —— 即含媒体文件、但名字不符合
    _images / _配图 约定的目录，系统因此识别不到它，配图就丢了。

    典型三种错法（都真实遇到过）：
      1. 少了前导下划线：`书名images`        → 应为 `书名_images`
      2. 用了别的前缀：   `书名_image` / `书名配图`（无下划线）
      3. 完全没有后缀：   `书名`              （与 TXT 同名的目录）

    第 3 种需要与 TXT 基名比对才能判断：目录名 == 某个 TXT 的基名，
    说明它是「本该带后缀的配图目录」而不是普通子目录。

    返回 list[dict]：folder / folder_name / suggestion / media_count / reason
    """
    results = []
    if not os.path.isdir(NOVEL_DIR):
        return results

    txt_basenames = set()
    try:
        entries = os.listdir(NOVEL_DIR)
        for f in entries:
            if f.lower().endswith('.txt'):
                txt_basenames.add(os.path.splitext(f)[0].lower())
    except OSError as e:
        logger.warning(f"读取小说目录失败，无法检测配图文件夹命名: {e}")
        return results

    media_exts = (IMAGE_MEDIA_EXTENSIONS | VIDEO_MEDIA_EXTENSIONS | AUDIO_MEDIA_EXTENSIONS)

    # 常见的错误后缀写法 → 正确写法
    bad_suffixes = [
        ('images', '_images'), ('_image', '_images'), ('image', '_images'),
        ('_imgs', '_images'), ('imgs', '_images'), ('_img', '_images'), ('img', '_images'),
        ('_插图', '_配图'), ('插图', '_配图'), ('_配图夹', '_配图'),
        ('配图', '_配图'),      # 无下划线
        ('_pics', '_配图'), ('pics', '_配图'),
        ('_图', '_配图'), ('图', '_配图'),
    ]

    for entry in entries:
        full = os.path.join(NOVEL_DIR, entry)
        if not os.path.isdir(full):
            continue
        if entry.startswith('.'):
            continue
        # 已规范命名的跳过
        if entry.endswith('_images') or entry.endswith('_配图'):
            continue

        # 递归统计媒体文件（限深 3 层）
        media_count = 0
        base_depth = full.rstrip(os.sep).count(os.sep)
        try:
            for root, dirs, files in os.walk(full):
                if root.rstrip(os.sep).count(os.sep) - base_depth >= 3:
                    dirs[:] = []
                for f in files:
                    if f.startswith('.'):
                        continue
                    if os.path.splitext(f)[1].lower() in media_exts:
                        media_count += 1
        except OSError:
            continue
        if media_count == 0:
            continue

        suggestion = None
        reason = None

        # 1) 与某个 TXT 基名完全相同 → 缺后缀
        if entry.lower() in txt_basenames:
            suggestion = entry + '_images'
            reason = '缺少 _images / _配图 后缀'
        else:
            # 2) 结尾看起来像配图后缀但少下划线/写错
            for bad, good in bad_suffixes:
                if entry.lower().endswith(bad):
                    head = entry[:-len(bad)]
                    if head:
                        suggestion = head + good
                        reason = '后缀写作 “%s”，应为 “%s”' % (bad, good)
                    break

        if reason is None:
            continue

        if suggestion and os.path.isdir(os.path.join(NOVEL_DIR, suggestion)):
            reason += '（建议的目标名已存在，改名会冲突）'

        results.append({
            'folder': full,
            'folder_name': entry,
            'suggestion': suggestion,
            'media_count': media_count,
            'reason': reason,
            'base_name': (_strip_media_suffix(suggestion) if suggestion else entry),
        })

    results.sort(key=lambda x: -x['media_count'])
    return results


def _strip_media_suffix(name):
    """去掉 _images / _配图 后缀"""
    for suf in ('_images', '_配图'):
        if name.endswith(suf):
            return name[:-len(suf)]
    return name

def load_media_ignore_list():
    """加载媒体检测忽略列表（保证返回 list）。"""
    data = load_json_file(MEDIA_IGNORE_FILE, [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get('file_path')]


def save_media_ignore_list(ignore_list):
    """保存媒体检测忽略列表。"""
    return save_json_file(MEDIA_IGNORE_FILE, list(ignore_list or []))

@app.route('/api/media/ignore/list', methods=['GET'])
def api_media_ignore_list():
    """获取忽略列表"""
    return jsonify({
        'success': True,
        'ignore_list': load_media_ignore_list()
    })


@app.route('/api/media/ignore/add', methods=['POST'])
def api_media_ignore_add():
    """添加忽略项"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    # 校验路径是否在 NOVEL_DIR 内（允许文件夹路径，孤立配图场景）
    real_path = os.path.realpath(file_path)
    if not is_path_within(NOVEL_DIR, real_path):
        return jsonify({'success': False, 'message': '路径不合法'})

    ignore_list = load_media_ignore_list()
    new_key = _media_path_key(real_path)

    for item in ignore_list:
        if _media_path_key(item.get('file_path')) == new_key:
            return jsonify({'success': False, 'message': '已存在忽略列表中'})

    ignore_list.append({
        'file_path': real_path,
        'reason': reason,
        'added_at': datetime.now().isoformat(),
    })

    save_media_ignore_list(ignore_list)
    return jsonify({'success': True, 'message': '已添加到忽略列表'})


@app.route('/api/media/ignore/remove', methods=['POST'])
def api_media_ignore_remove():
    """移除忽略项"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target_key = _media_path_key(file_path)
    ignore_list = load_media_ignore_list()
    new_list = [item for item in ignore_list
                if _media_path_key(item.get('file_path')) != target_key]

    save_media_ignore_list(new_list)
    return jsonify({'success': True, 'message': '已从忽略列表中移除'})


@app.route('/api/media/ignore/clear', methods=['POST'])
def api_media_ignore_clear():
    """清空忽略列表"""
    save_media_ignore_list([])
    return jsonify({'success': True, 'message': '已清空忽略列表'})


@app.route('/api/media/ignore/update', methods=['POST'])
def api_media_ignore_update():
    """更新忽略项的备注原因"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target_key = _media_path_key(file_path)
    ignore_list = load_media_ignore_list()
    found = False
    for item in ignore_list:
        if _media_path_key(item.get('file_path')) == target_key:
            item['reason'] = reason
            found = True
            break

    if not found:
        return jsonify({'success': False, 'message': '忽略项不存在'})

    save_media_ignore_list(ignore_list)
    return jsonify({'success': True, 'message': '备注已更新'})


# ==================== 表情映射 API ====================
def load_emoji_mapping():
    default_mapping = {
        "微笑": "😊", "大笑": "😂", "偷笑": "😏", "得意": "😎",
        "调皮": "😜", "吐舌": "😝", "眨眼": "😉", "害羞": "😊",
        "尴尬": "😅", "冷汗": "😰", "惊讶": "😲", "惊恐": "😱",
        "流泪": "😢", "大哭": "😭", "伤心": "😔", "生气": "😠",
        "愤怒": "🤬", "抓狂": "🤯", "无语": "😑",
    }
    return load_json_file(EMOJI_MAPPING_FILE, default_mapping)


def load_image_mapping():
    default_mapping = {
        "抠鼻": "/static/emojis/koubi.png",
        "狗头": "/static/emojis/doge.png",
        "旺柴": "/static/emojis/wangchai.png"
    }
    return load_json_file(IMAGE_MAPPING_FILE, default_mapping)


@app.route('/api/emoji/image-mapping')
def get_image_mapping():
    return jsonify(load_image_mapping())


@app.route('/api/emoji/image-mapping/save', methods=['POST'])
def save_image_mapping():
    try:
        mapping = request.get_json()
        save_json_file(IMAGE_MAPPING_FILE, mapping)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@app.route('/api/emoji/mapping')
def get_emoji_mapping():
    return jsonify(load_emoji_mapping())


# ===================== 跨行括号高亮 =====================
_FW_INDENT_RE = re.compile(r'(?m)^[ \t\u3000]+')


def _collapse_fullwidth_indent(content):
    """把每行开头的连续全角/半角空白压成最多两个 &emsp;

    TXT 正文常用整串全角空格做缩进/居中排版。若逐字符换成 &emsp;，
    行首会出现几十个全角宽、又不允许断行的占位符，把行撑出容器，
    移动端就表现为「这一章可以左右拖动」。这里只保留最多两个（约两字缩进）。
    """
    if not content:
        return content

    def _repl(match):
        return '&emsp;&emsp;' if match.group(0) else ''

    return _FW_INDENT_RE.sub(_repl, content)


def highlight_crossline_brackets(text):
    """给跨行的引号/括号加高亮 span

    注意：本函数会插入 HTML 标签，正文先做 HTML 转义，避免 TXT 里的
    <script>/<img onerror> 之类内容被浏览器当代码执行。
    """
    if not text:
        return text

    bracket_pairs = [
        ('“', '”', 'highlight-quote-double'),
        ('‘', '’', 'highlight-quote-single'),
        ('（', '）', 'highlight-bracket'),
        ('【', '】', 'highlight-square-bracket'),
        ('《', '》', 'highlight-book'),
        ('「', '」', 'highlight-quote-double'),
        ('『', '』', 'highlight-quote-single'),
        ('[', ']', 'highlight-square-bracket-1'),
        ('［', '］', 'highlight-square-bracket-1'),
        ('〔', '〕', 'highlight-square-bracket-1'),   # 龟甲括号，与［］同档
        ('〖', '〗', 'highlight-hollow-bracket'),
        ('｛', '｝', 'highlight-bracket'),             # 全角花括号，与（）同档
    ]

    # 先转义，避免小说正文中的 <script>/<img onerror> 等被 |safe 输出后执行
    result = html_escape(text)

    for left, right, css_class in bracket_pairs:
        pattern = re.compile(
            f'{re.escape(left)}([^{re.escape(left)}{re.escape(right)}]*?){re.escape(right)}',
            re.DOTALL
        )

        def repl(match, left=left, right=right, css_class=css_class):
            content = match.group(1)
            if '\n' not in content:
                return match.group(0)

            content = _collapse_fullwidth_indent(content)

            # 关键：不要用 <br> 把整段压成一行。
            # 调用方会把结果按 '\n' 重新切成多行，每行渲染成独立的
            # <div class="content-line">，这样跨行引号的每一行都能各自
            # 应用 text-indent（用 <br> 的话第 2 行起算「续行」，没有缩进）。
            #
            # 每一行都包一个完整、闭合的 <span>，保证切行后每段 HTML 都合法。
            parts = content.split('\n')
            wrapped = []
            for idx, part in enumerate(parts):
                head = left if idx == 0 else ''
                tail = right if idx == len(parts) - 1 else ''
                wrapped.append(f'<span class="{css_class}">{head}{part}{tail}</span>')
            return '\n'.join(wrapped)

        result = pattern.sub(repl, result)

    return result

# ==================== TXT 文件体检/修复 ====================

FULLWIDTH_LETTER_RE = re.compile(r'[Ａ-Ｚａ-ｚ]')
FULLWIDTH_DIGIT_RE = re.compile(r'[０-９]')
FULLWIDTH_SPACE_RE = re.compile(r'\u3000')
FULLWIDTH_COMMON_PUNCT_RE = re.compile(r'[，。！？；：\u201c\u201d\u2018\u2019（）《》【】、…—]')
FULLWIDTH_SYMBOL_RE = re.compile(r'[＂＃＄％＆＇＊＋－．／＜＝＞＠［＼］＾＿｀｛｜｝～]')
CJK_RE = re.compile(r'[\u4e00-\u9fff]')
COMMON_CN_PUNCT_RE = re.compile(r'[，。！？；：\u201c\u201d\u2018\u2019（）《》【】、…—]')
CONTROL_RE = re.compile(r'[\x01-\x08\x0b\x0c\x0e-\x1f]')
ZERO_WIDTH_RE = re.compile(r'[\u200b\u200c\u200d\ufeff]')
# 双重编码乱码：UTF-8 被按 latin1/gbk 解读后的典型残留。
# 要求至少连续两组匹配，避免把正常文本里单个 Ã/Â 误判为乱码。
# ⚠️ 0xA0（不换行空格 NBSP）必须排除：老的 [\x80-\xff]{3,} 会把「连续 3 个以上 NBSP」
# 当成双重编码乱码，而 NBSP 在编辑器里和普通空格长得一样 —— 用户在体检页看到报「典型乱码」，
# 回文件里却怎么也搜不到（2026-11-17 剑哥报的就是这个，实际是 4 组 U+00A0×3）。
# 真正的 UTF-8→latin1 残留一定含 0x81~0x9F 或 0xA1~0xFF 的字节，缩小范围不影响检出。
MOJIBAKE_RE = re.compile(r'(?:锟斤拷|烫烫烫|屯屯屯|ï»¿|[\x81-\x9f\xa1-\xff]{3,})')
UNICODE_LINE_SEP_RE = re.compile(r'[\u2028\u2029]')
PRIVATE_USE_RE = re.compile(r'[\ue000-\uf8ff]')
ASCII_PRINTABLE_RE = re.compile(r'[\x20-\x7e]')
# 单次扫描：零宽 / 控制 / 空字符 / 替换字符 / 私用区
SUSPICIOUS_SCAN_RE = re.compile(
    '[\x00\ufffd'
    '\x01-\x08\x0b\x0c\x0e-\x1f'
    '​‌‍﻿'
    '\ue000-\uf8ff]'
)
ASCII_PRINTABLE_RE = re.compile(r'[\x20-\x7e]')
# 单次扫描：零宽 / 控制 / 空字符 / 替换字符 / 私用区
SUSPICIOUS_SCAN_RE = re.compile(
    '[\x00\ufffd'
    '\x01-\x08\x0b\x0c\x0e-\x1f'
    '\u200b\u200c\u200d\ufeff'
    '\ue000-\uf8ff]'
)
# 采样字节数（受字符边界对齐，避免误判大文件）
ENCODING_SAMPLE_LIMIT = 2 * 1024 * 1024


def _mojibake_label(seg):
    """把一段命中的乱码变成体检页上能看懂的标签。

    能看见的直接显示原文（锟斤拷 / 烫烫烫）；整段都是不可见字符（控制符、NBSP 之类）时
    显示码位，否则体检页会渲染成一串空白，用户拿着它去文件里搜必然搜不到。
    """
    if not seg:
        return ''
    if all((not c.isprintable()) or c.isspace() for c in seg):
        return 'U+%04X ×%d' % (ord(seg[0]), len(seg))
    return seg


def _score_candidate_text(text):
    """给候选编码解码出的文本打分，分越高越像正常中文 TXT。"""
    if not text:
        return -1e9, {}

    total = max(len(text), 1)
    cjk = len(CJK_RE.findall(text))
    common_punct = len(COMMON_CN_PUNCT_RE.findall(text))
    ascii_printable = len(ASCII_PRINTABLE_RE.findall(text))
    replacement = text.count('\ufffd')
    controls = len(CONTROL_RE.findall(text))
    zero_width = len(ZERO_WIDTH_RE.findall(text))
    mojibake = len(MOJIBAKE_RE.findall(text))
    private_use = len(PRIVATE_USE_RE.findall(text))

    # 「干净可读字符」占比：正确解码时正文几乎全是汉字/中文标点/空格/换行。
    clean = cjk + common_punct + ascii_printable
    clean_ratio = clean / total

    score = (
        cjk * 3.0
        + common_punct * 5.0
        + ascii_printable * 0.2
        + clean_ratio * 60.0
        - replacement * 80.0
        - controls * 40.0
        - zero_width * 30.0
        - mojibake * 60.0
        - private_use * 60.0
    )
    detail = {
        'cjk': cjk,
        'common_punctuation': common_punct,
        'ascii_printable': ascii_printable,
        'replacement': replacement,
        'controls': controls,
        'zero_width': zero_width,
        'mojibake': mojibake,
        'private_use': private_use,
    }
    return score / total * 1000.0, detail


def _align_utf8_boundary(chunk):
    """回退到最近的合法 UTF-8 起始边界，避免采样把多字节字符切成两半。"""
    for back in range(0, 5):
        end = len(chunk) - back
        if end <= 0:
            break
        try:
            chunk[:end].decode('utf-8')
            return chunk[:end]
        except UnicodeDecodeError:
            continue
    return chunk


def _looks_like_utf8(chunk):
    """判定字节流是否为合法 UTF-8；仅容忍尾部最多 4 字节的残缺字符。"""
    try:
        chunk.decode('utf-8')
        return True
    except UnicodeDecodeError as exc:
        return exc.start >= len(chunk) - 4


def _detect_text_encoding(raw_data):
    """检测 TXT 编码：BOM -> 严格 UTF-8 -> 多候选解码评分。"""
    sample = _align_utf8_boundary(raw_data[:ENCODING_SAMPLE_LIMIT])
    info = {
        'detected': 'utf-8',
        'confidence': 0.0,
        'is_utf8': True,
        'has_bom': False,
        'bom_type': None,
        'strict_utf8_ok': False,
        'candidates': [],
        'chardet': None,
    }

    if sample.startswith(b'\xef\xbb\xbf'):
        info.update({
            'detected': 'utf-8-sig',
            'confidence': 1.0,
            'is_utf8': True,
            'has_bom': True,
            'bom_type': 'utf-8',
            'strict_utf8_ok': True,
        })
        return info
    if sample.startswith(b'\xff\xfe'):
        info.update({
            'detected': 'utf-16-le',
            'confidence': 1.0,
            'is_utf8': False,
            'has_bom': True,
            'bom_type': 'utf-16-le',
            'strict_utf8_ok': False,
        })
        return info
    if sample.startswith(b'\xfe\xff'):
        info.update({
            'detected': 'utf-16-be',
            'confidence': 1.0,
            'is_utf8': False,
            'has_bom': True,
            'bom_type': 'utf-16-be',
            'strict_utf8_ok': False,
        })
        return info

    info['strict_utf8_ok'] = _looks_like_utf8(sample)

    try:
        detected = chardet.detect(sample[:100000]) or {}
        info['chardet'] = {
            'encoding': detected.get('encoding'),
            'confidence': detected.get('confidence', 0),
        }
    except Exception:
        info['chardet'] = None

    # 无 BOM 的 UTF-16 极少见（ASCII/西文文件误判成 utf-16 的重灾区），
    # 因此只有带 BOM 时才把 utf-16 纳入候选，避免抢占真实编码。
    candidates = ['utf-8', 'gb18030', 'gbk', 'big5']
    if raw_data.startswith(b'\xff\xfe') or raw_data.startswith(b'\xfe\xff'):
        candidates += ['utf-16-le', 'utf-16-be']
    chardet_encoding = (info['chardet'] or {}).get('encoding') or ''
    chardet_encoding = chardet_encoding.lower().replace('-', '')

    scored = []
    for enc in candidates:
        if enc.startswith('utf-8') and _looks_like_utf8(sample):
            text = sample.decode('utf-8', errors='ignore')
        else:
            try:
                text = sample.decode(enc)
            except UnicodeDecodeError:
                continue
        score, detail = _score_candidate_text(text)
        if enc == 'utf-8' and info['strict_utf8_ok']:
            score += 35.0
        if chardet_encoding:
            if enc in ('gbk', 'gb18030') and chardet_encoding in ('gb2312', 'gbk', 'gb18030'):
                score += 25.0
            elif enc == 'big5' and chardet_encoding == 'big5':
                score += 25.0
            elif enc == 'utf-8' and chardet_encoding in ('utf8', 'ascii'):
                score += 25.0
            elif enc == 'utf-16-le' and chardet_encoding in ('utf16le', 'utf16'):
                score += 25.0
            elif enc == 'utf-16-be' and chardet_encoding == 'utf16be':
                score += 25.0
        scored.append({'encoding': enc, 'score': round(score, 3), 'detail': detail})

    scored.sort(key=lambda x: x['score'], reverse=True)
    info['candidates'] = scored

    if info['strict_utf8_ok'] and (not scored or scored[0]['encoding'] == 'utf-8' or scored[0]['score'] < 30):
        info['detected'] = 'utf-8'
        info['is_utf8'] = True
        info['confidence'] = min(1.0, max(0.5, (scored[0]['score'] if scored else 50.0) / 200.0))
        return info

    if scored:
        best = scored[0]
        info['detected'] = best['encoding']
        info['is_utf8'] = best['encoding'] in ('utf-8', 'utf-8-sig')
        info['confidence'] = min(1.0, max(0.1, best['score'] / 300.0))
    else:
        info['detected'] = 'utf-8'
        info['is_utf8'] = True
        info['confidence'] = 0.0

    return info


def _count_line_endings(raw_data, encoding):
    """统计 LF / CRLF / CR；UTF-16 按双字节换行处理。

    使用 bytes.count 而非逐字节遍历，速度提升约 55 倍
    （逐字节 while 循环是体检性能瓶颈之一）。
    """
    enc = (encoding or '').lower()

    if enc.startswith('utf-16-le'):
        # LE：低字节在前。CRLF 为 0D 00 0A 00
        crlf = raw_data.count(b'\x0d\x00\x0a\x00')
        cr = raw_data.count(b'\x0d\x00') - crlf
        lf = raw_data.count(b'\x0a\x00') - crlf
    elif enc.startswith('utf-16-be'):
        # BE：高字节在前。CRLF 为 00 0D 00 0A
        crlf = raw_data.count(b'\x00\x0d\x00\x0a')
        cr = raw_data.count(b'\x00\x0d') - crlf
        lf = raw_data.count(b'\x00\x0a') - crlf
    else:
        crlf = raw_data.count(b'\x0d\x0a')
        lf = raw_data.count(b'\x0a') - crlf
        cr = raw_data.count(b'\x0d') - crlf

    types = []
    if lf:
        types.append('LF')
    if crlf:
        types.append('CRLF')
    if cr:
        types.append('CR')
    is_mixed = len(types) > 1

    if is_mixed:
        line_endings = 'mixed'
    elif types:
        line_endings = types[0]
    else:
        line_endings = 'unknown'

    if enc.startswith('utf-16-le'):
        missing_final_newline = not raw_data.endswith((b'\x0a\x00', b'\x0d\x00'))
    elif enc.startswith('utf-16-be'):
        missing_final_newline = not raw_data.endswith((b'\x00\x0a', b'\x00\x0d'))
    else:
        missing_final_newline = not raw_data.endswith((b'\x0a', b'\x0d'))

    return {
        'lf': lf,
        'crlf': crlf,
        'cr': cr,
        'types': types,
        'is_mixed': is_mixed,
        'line_endings': line_endings,
        'missing_final_newline': missing_final_newline,
        'unicode_separators': 0,
    }


def _issue(category, level, message, **extra):
    item = {
        'category': category,
        'type': category,
        'level': level,
        'message': message,
    }
    item.update(extra)
    return item


def _count_fullwidth(content):
    letters = FULLWIDTH_LETTER_RE.findall(content)
    digits = FULLWIDTH_DIGIT_RE.findall(content)
    spaces = FULLWIDTH_SPACE_RE.findall(content)
    common_punct = FULLWIDTH_COMMON_PUNCT_RE.findall(content)
    symbols = FULLWIDTH_SYMBOL_RE.findall(content)

    examples = []
    for group in (letters, digits, spaces, symbols, common_punct):
        for ch in group:
            if ch not in examples:
                examples.append(ch)
            if len(examples) >= 12:
                break
        if len(examples) >= 12:
            break

    # 全角空格(U+3000)是中文 TXT 常见的段首缩进，属于正常排版，不计为问题
    suspicious_total = len(letters) + len(digits) + len(symbols)
    return {
        'total': suspicious_total,
        'all_total': suspicious_total + len(spaces) + len(common_punct),
        'letters': len(letters),
        'digits': len(digits),
        'spaces': len(spaces),
        'symbols': len(symbols),
        'common_punctuation': len(common_punct),
        'examples': examples,
    }


def _count_fullwidth_alnum(content):
    """统计全角字母/数字（对齐桌面脚本「检查全角字符.py」的口径）。

    只数 ０-９ 和 Ａ-Ｚａ-ｚ —— 这些才是真正该转半角的。
    全角标点与符号（～ ＊ ％ ＃ 等）在中文排版里很常见也基本无害，**不计入**：
    实测库里 120 本随机抽样，含全角符号的有 72%，但含全角字母/数字的是 0 本，
    把符号算进来只会让大片书变成"有问题"。
    """
    letters = FULLWIDTH_LETTER_RE.findall(content)
    digits = FULLWIDTH_DIGIT_RE.findall(content)
    examples = []
    for ch in letters + digits:
        if ch not in examples:
            examples.append(ch)
        if len(examples) >= 12:
            break
    return {
        'letters': len(letters),
        'digits': len(digits),
        'total': len(letters) + len(digits),
        'examples': examples,
    }


# ==================== 繁体字残留检测 ====================
# 单字级判定：字做「繁→简」转换，转换后变化的就是繁体字。
# 误报源是简繁通用字（乾/瞭 等在简体里也合法），进白名单不报。
# 白名单存 data/traditional_whitelist.json，剑哥可手动编辑，改完即时生效
# （按文件 mtime 自动重载，不用重启）。
# 软依赖 zhconv：缺失时该检测项自动跳过，不影响其他检测。
try:
    from zhconv import convert as _zh_hans_convert
except ImportError:
    _zh_hans_convert = None

TRADITIONAL_WHITELIST_FILE = os.path.join(DATA_DIR, 'traditional_whitelist.json')

# 默认白名单：只收「在简体中文语境里确实合法」的字。
# 注意：藉（借口）、麽（什么）这类该报的不在名单里 —— 那是繁体残留不是通用字。
DEFAULT_TRADITIONAL_WHITELIST = [
    '乾',  # 乾隆、乾坤（简体合法）
    '瞭',  # 瞭望（liào，简体合法）
    '濛',  # 人名/空濛（GBK 内合法用字）
    '拚',  # 拚 的异体，GBK 内合法
    '昇',  # 人名用字（李昇）
    '钜',  # 钜惠、钜变（GBK 内合法用字）
    '牴',  # GBK 异体（抵触的本字）
    '牠',  # 旧文本指动物的它
    '怱',  # 匆 的异体
    '扞',  # 捍 的异体（扞卫）
    '吚',  # 咿 的异体（吚唔）
    '蹻',  # 履蹻（GBK 内合法用字）
]

_TRAD_WL_CACHE = {'mtime': None, 'set': set()}

# 放心替换词表：data/traditional_word_fixes.json，词组级繁→简映射。
# 只收无歧义词（拚命/瞭解/钜细 等），乾/濛 这类多音字不进表，
# 所以可以安全地批量替换 —— 剑哥改文件后按 mtime 自动重载。
TRADITIONAL_WORD_FIXES_FILE = os.path.join(DATA_DIR, 'traditional_word_fixes.json')

_TRAD_WORDS_CACHE = {'mtime': None, 'words': {}}


def _load_traditional_word_fixes():
    try:
        mtime = os.stat(TRADITIONAL_WORD_FIXES_FILE).st_mtime
    except OSError:
        return {}
    if mtime == _TRAD_WORDS_CACHE['mtime'] and _TRAD_WORDS_CACHE['words']:
        return _TRAD_WORDS_CACHE['words']
    data = load_json_file(TRADITIONAL_WORD_FIXES_FILE, {})
    words = data.get('words') if isinstance(data, dict) else None
    if not isinstance(words, dict):
        words = {}
    words = dict((str(k), str(v)) for k, v in words.items() if k and v)
    _TRAD_WORDS_CACHE['mtime'] = mtime
    _TRAD_WORDS_CACHE['words'] = words
    return words


def _load_traditional_whitelist():
    """加载白名单；文件缺失时用默认名单自动创建。改动后（mtime 变化）自动重载。"""
    try:
        mtime = os.stat(TRADITIONAL_WHITELIST_FILE).st_mtime
    except OSError:
        mtime = None
    if mtime == _TRAD_WL_CACHE['mtime'] and _TRAD_WL_CACHE['set']:
        return _TRAD_WL_CACHE['set']

    data = load_json_file(TRADITIONAL_WHITELIST_FILE, None)
    if not isinstance(data, dict) or 'whitelist' not in data:
        # 首次运行：把默认名单写成文件，方便剑哥直接编辑
        save_json_file(TRADITIONAL_WHITELIST_FILE, {
            '_说明': '繁体字检测白名单：列表里的字不按繁体残留报告。'
                     '加/删字后保存即可，检测时自动生效，无需重启。',
            'whitelist': DEFAULT_TRADITIONAL_WHITELIST,
        }, indent=2)
        data = {'whitelist': list(DEFAULT_TRADITIONAL_WHITELIST)}
        try:
            mtime = os.stat(TRADITIONAL_WHITELIST_FILE).st_mtime
        except OSError:
            mtime = None

    chars = set()
    for ch in data.get('whitelist') or []:
        if isinstance(ch, str) and ch:
            chars.update(ch)  # 支持一个元素里塞多个字
    _TRAD_WL_CACHE['mtime'] = mtime
    _TRAD_WL_CACHE['set'] = chars
    return chars


_TRAD_CONV_CACHE = {}


def _is_traditional_char(ch):
    """单字繁简判定（带全局缓存，全库扫描时只算一遍每字）。"""
    flag = _TRAD_CONV_CACHE.get(ch)
    if flag is None:
        try:
            flag = (_zh_hans_convert(ch, 'zh-hans') != ch)
        except Exception:
            flag = False
        _TRAD_CONV_CACHE[ch] = flag
    return flag


def _count_traditional_chars(content):
    """统计正文里的繁体字（跳过白名单通用字，白名单可编辑、即时生效）。"""
    trad = {'total': 0, 'kinds': 0, 'examples': [], 'counts': {}}
    if _zh_hans_convert is None:
        trad['unavailable'] = True
        return trad
    wl = _load_traditional_whitelist()
    counts = {}
    for ch in set(content):
        if ch in wl:
            continue
        if _is_traditional_char(ch):
            counts[ch] = content.count(ch)
    trad['kinds'] = len(counts)
    trad['total'] = sum(counts.values())
    # 示例字按出现次数从多到少排，最前面的是「嫌疑最大」的
    trad['examples'] = sorted(counts, key=counts.get, reverse=True)
    trad['counts'] = counts
    return trad


# 方角引号「」『』：繁体/日文排版或转换残留常用，简体正文一般用“”‘’。
# 只报出现次数和行号，不自动替换 —— 作者有意使用时改掉会破坏原意。
CORNER_QUOTE_CHARS = ('「', '」', '『', '』')


def _count_corner_quotes(content):
    """统计方角引号「」『』的出现次数与命中的前若干行号。"""
    counts = dict((ch, content.count(ch)) for ch in CORNER_QUOTE_CHARS)
    total = sum(counts.values())
    stats = {
        'total': total,
        'counts': counts,
        'line_count': 0,
        'lines': [],
    }
    if not total:
        return stats

    # 先用 str.count 快速判有无；真有再逐行取行号，避免全量体检时白扫一遍
    lines = []
    for ln, line in enumerate(content.splitlines(), 1):
        if ('「' in line or '」' in line or '『' in line or '』' in line):
            lines.append(ln)
    stats['line_count'] = len(lines)
    stats['lines'] = lines[:20]
    return stats


# 「括号未成对」检测：只查全角〔〕和｛｝。
# 半角 { } 在小说正文里几乎不出现，加进来只会制造噪音；〔〕｛｝ 常被作者
# 用来标编号、注释或分隔，跨行使用很普遍，所以按全文扫、不按行判断。
# 未成对检测支持的符号对。
# 原设计只有〔〕｛｝（正文里常跨行的编号写法），但实测抽样 80 本：这两对 0 命中，
# 而双引号 15% 的书数量不等、圆括号 5%、书名号 3% —— 所以补上实际在用的符号。
# 只收全角：半角 () 常见于颜文字、英文和数学写法，计数差值不代表残缺，会大幅误报。
UNPAIRED_BRACKET_PAIRS = [
    ('“', '”'),   # “”
    ('‘', '’'),   # ‘’
    ('（', '）'),   # （）
    ('《', '》'),   # 《》
    ('【', '】'),   # 【】
    ('〔', '〕'),   # 〔〕
    ('｛', '｝'),   # ｛｝
]

# 只匹配括号字符本身的正则：检测时跳过正文其他字符（C 级跳转），
# 替代逐字符 Python 循环 —— 实测 6.7 倍提速，结果完全一致（2026-12-10）。
UNPAIRED_BRACKET_RE = re.compile(
    '[' + re.escape(''.join(l + r for l, r in UNPAIRED_BRACKET_PAIRS)) + ']')


def _count_unpaired_brackets(content):
    """统计 UNPAIRED_BRACKET_PAIRS 里各符号对的配对情况（全文扫描，允许跨行）。

    按栈配对：闭符号多于开符号时记「多余闭合」，扫完栈里还剩下的记「未闭合」。
    行号**全量保留**：栈里剩下的就是真正没配上的那些，每一处都得回原文手动补，
    只给前 5 个等于让用户自己再找一遍（2026-11-12 改）。

    **一次遍历统计全部符号**：以前是「每个符号对扫一遍全文」，加到 7 对就是 7 遍，
    全量体检（几千本）会明显变慢；现在用两张查表 + 各自的栈，单遍搞定。

    遍历本身也不再逐字符走 Python：用 UNPAIRED_BRACKET_RE 只落在括号字符上，
    行号用 content.count('\n', ...) 增量推进。实测 6.7 倍提速，结果与逐字符版
    完全一致（2026-12-10，60 本抽样零差异）。
    """
    stats = {}
    stacks = {}
    for left, right in UNPAIRED_BRACKET_PAIRS:
        key = left + right
        stats[key] = {
            'open': 0,
            'close': 0,
            'unclosed_count': 0,
            'unclosed_lines': [],
            'extra_close_count': 0,
            'extra_close_lines': [],
            'balanced': True,
        }
        stacks[key] = []
    left_map = dict((l, l + r) for l, r in UNPAIRED_BRACKET_PAIRS)
    right_map = dict((r, l + r) for l, r in UNPAIRED_BRACKET_PAIRS)

    ln = 1
    pos = 0
    for m in UNPAIRED_BRACKET_RE.finditer(content):
        start = m.start()
        # 命中点之前跨过的换行数 = 当前行的推进量
        ln += content.count('\n', pos, start)
        pos = start
        ch = m.group()
        key = left_map.get(ch)
        if key:
            stats[key]['open'] += 1
            stacks[key].append(ln)
        else:
            key = right_map[ch]
            stats[key]['close'] += 1
            if stacks[key]:
                stacks[key].pop()
            else:
                stats[key]['extra_close_count'] += 1
                stats[key]['extra_close_lines'].append(ln)
                stats[key]['balanced'] = False
    ln += content.count('\n', pos)

    for key, st in stats.items():
        st['unclosed_count'] = len(stacks[key])
        st['unclosed_lines'] = stacks[key]
        if stacks[key]:
            st['balanced'] = False
    return stats

def _format_line_numbers(lines, per_line=10):
    """把行号排成每行 per_line 个，配前端的 white-space:pre-wrap 显示。

    一本书漏几十个引号时，全挤在一行会有几百字、看不过来。
    """
    chunks = [lines[i:i + per_line] for i in range(0, len(lines), per_line)]
    return '\n'.join('、'.join(map(str, c)) for c in chunks)


def _convert_fullwidth_text(text):
    """全角转半角：处理字母/数字/空格/非常用标点，保留中文常用标点。"""
    preserve = set('，。！？；：\u201c\u201d\u2018\u2019（）《》【】、…—')
    translation = {}
    for code in range(0xFF01, 0xFF5F):
        ch = chr(code)
        if ch in preserve:
            continue
        translation[code] = chr(code - 0xFEE0)
    translation[ord('\u3000')] = ' '
    return text.translate(translation)


# 体检可选项目（编码 / 换行符 / 乱码与可疑字符），由体检页的勾选栏决定只跑哪些。
# 全量体检几千本，全跑很慢，所以支持按项跳过。
def _want_check(checks, key):
    """checks 为空 / None 表示全跑（兼容老调用）。"""
    return not checks or key in checks


def _clamp_layout_opts(opts):
    """清洗前端传来的分章排版参数，避免乱传导致全量体检跑几小时或误报。"""
    opts = opts if isinstance(opts, dict) else {}

    def as_int(key, default, low, high):
        try:
            val = int(opts.get(key))
        except (TypeError, ValueError):
            return default
        return max(low, min(high, val))

    rest = as_int('rest_limit', _CH_REST_LIMIT, 10, 200)
    return {
        'rest_limit': rest,
        # 三级标题各自的阈值；前端没传时沿用统一的 rest_limit
        'rest_limit_lv1': as_int('rest_limit_lv1', rest, 10, 200),
        'rest_limit_lv2': as_int('rest_limit_lv2', rest, 10, 200),
        'rest_limit_lv3': as_int('rest_limit_lv3', rest, 10, 200),
    }


CHAPTER_CHECK_KEYS = ('layout', 'missing')


def normalize_chapter_checks(raw):
    """清洗前端传来的检测项；空/非法一律当全跑，兼容老调用。"""
    if not isinstance(raw, (list, tuple, set)):
        return list(CHAPTER_CHECK_KEYS)
    picked = [k for k in raw if k in CHAPTER_CHECK_KEYS]
    return picked or list(CHAPTER_CHECK_KEYS)


def check_chapter_layout(file_path, rest_limit=None, checks=None, rest_limits=None):
    """章节检测：单本书的排版问题 + 序号缺号/重号。

    checks 决定跑哪几项：'layout'（标题正文同行）、'missing'（缺号/重号）。
    为空表示全跑，兼容老调用。
    rest_limits 传 _clamp_layout_opts 的结果（含 rest_limit_lv1/2/3），
    三级标题分别按各自阈值判「标题正文同行」。
    返回结构刻意做窄：只带定位所需信息，不跑编码/乱码检测。
    """
    opts = _clamp_layout_opts({'rest_limit': rest_limit})
    want_layout = _want_check(checks, 'layout')
    want_missing = _want_check(checks, 'missing')
    result = {
        'file_path': file_path,
        'filename': os.path.basename(file_path),
        'file_size': 0,
        'total_lines': 0,
        'scanned_lines': 0,
        'chapter_count': None,
        'layout_total': None,
        'problems': [],
        'missing': None,
        'checks': [k for k in CHAPTER_CHECK_KEYS
                   if (k == 'layout' and want_layout) or (k == 'missing' and want_missing)],
        'is_readable': True,
        'error': None,
    }

    try:
        if not os.path.exists(file_path):
            result['is_readable'] = False
            result['error'] = '文件不存在'
            return result
        if not os.path.isfile(file_path):
            result['is_readable'] = False
            result['error'] = '不是有效文件'
            return result

        result['file_size'] = os.path.getsize(file_path)
        with open(file_path, 'rb') as f:
            raw_data = f.read()

        encoding_info = _detect_text_encoding(raw_data)
        encoding = encoding_info['detected']
        try:
            if encoding_info['bom_type'] == 'utf-16-le':
                content = raw_data[2:].decode('utf-16-le')
            elif encoding_info['bom_type'] == 'utf-16-be':
                content = raw_data[2:].decode('utf-16-be')
            else:
                content = raw_data.decode(encoding)
        except UnicodeDecodeError:
            content = raw_data.decode(encoding, errors='replace')
        if content.startswith('\ufeff'):
            content = content[1:]

        result['total_lines'] = content.count('\n') + content.count('\r') + 1
        if want_layout:
            # 排版检测扫全书（先提取章节候选再判合规），不再有行数上限
            layout_stats = {}
            result['problems'] = detect_chapter_layout_issues(
                content, rest_limit=opts['rest_limit'], rest_limits=rest_limits,
                stats=layout_stats
            )
            result['scanned_lines'] = result['total_lines']
            result['chapter_count'] = layout_stats.get('chapter_count', 0)
            # 全书实际命中数（problems 只保留前 max_items 条，两者不同时要提示前端）
            result['layout_total'] = layout_stats.get('layout_total', len(result['problems']))
        if want_missing:
            # 缺号要扫全文：章节号断在书尾的情况最多，只扫开头会漏
            result['missing'] = detect_chapter_missing(content)
        result['scanned_lines'] = max(
            result['scanned_lines'],
            result['total_lines'] if want_missing else 0
        )
    except Exception as e:
        result['is_readable'] = False
        result['error'] = str(e)
    return result


# ==================== 简介提取自检（体检项 'intro'） ====================
# 与详情页共用同一套 extract_intro_clean / is_valid_intro，口径不可能漂移。
# 只报「详情页会显示错内容」的情况，不报「这本书本来就没有简介」——
# 后者占全库近一半，全列出来只会淹没真正的问题。
_INTRO_RULE_VERSION = 4
# 只切前 5000 行：简介段再长也会撞上 3000 字上限被判「无简介」，
# 没必要为一次自检把 50MB 的书裂成上百万个字符串。
_INTRO_CHECK_MAX_LINES = 5000
# 简介里出现这些词说明提取起点跑偏、把文件头元数据吃进来了
_INTRO_META_HITS = ('书名：', '作者：', '标签：', '链接：')
# 简介超过这个字数就值得看一眼（正常简介很少上千字，多半是吃进了正文开头）。
# 2026-12-21 使用者定：1000 字报出太多短简介的正常书，抬到 1500。
_INTRO_TOO_LONG = 1500


def _clamp_intro_too_long(val):
    """简介「偏长」阈值的清洗：前端可调，乱传就退回默认值。

    下限 200 是因为正常简介几十到几百字，再低就全是噪音；
    上限 20000 只是防手滑填个天文数字把这项彻底关掉（真想关，把检测项取消勾选）。
    """
    try:
        num = int(val)
    except (TypeError, ValueError):
        return _INTRO_TOO_LONG
    return max(200, min(20000, num))


def _intro_invalid_reason(text):
    """简介没通过 is_valid_intro 的原因，用一句人话说明，供体检卡片展示。"""
    if len(text) <= 10:
        return '文字太短（≤10 字）'
    if not re.search(r'[，。！？；：、…⋯]|【[^】]+】', text):
        return '整段没有句读符'
    return '长度或格式不像简介'


def _intro_segment_chars(lines, start):
    """统计简介段的字数，口径照抄 extract_intro_clean 的收集规则。

    extract_intro_clean 一旦超过上限就 return '无简介'，没法回头知道那段到底多长；
    这里重走一遍同样的规则，只为把「超上限」和「压根没内容」区分开。
    """
    total = 0
    for raw in lines[start:]:
        t = _clean_line(raw)
        if is_chapter_line_strict(t):
            break
        if not t or is_image_line(t) or is_separator_line(t) or is_meta_line(t):
            continue
        total += len(t)
    return total


def check_intro_extraction(content, too_long=None):
    """体检用的简介提取自检。

    判定与详情页完全同源：extract_intro_clean 负责定位「元数据结束 → 首章标题」
    之间那一段，is_valid_intro 是详情页最后那道闸（不通过就降级成正文预览）。

    报这四种，其余情况一律沉默：
      1. 文件头写了「简介：」却没提取到——定位失败（或简介段超 3000 字上限被整段判成正文）
      2. 简介里混进 书名/作者/链接/标签——起点跑偏
      3. 提取到了但过不了校验——详情页显示的是正文预览
      4. 简介 ≥ too_long 字（默认 1500，体检页可调）——疑似把正文开头吃进来（info，不扣分）
    """
    limit = _clamp_intro_too_long(too_long) if too_long is not None else _INTRO_TOO_LONG
    info = {
        'checked': True,
        'has_marker': False,
        'marker_line': None,
        'start_line': 0,
        'is_none': True,
        'length': 0,
        'text_length': 0,
        'valid': False,
        'meta_hits': [],
        'snippet': '',
        'problems': [],
    }
    if not content:
        return info

    lines = re.split(r'\r\n|\r|\n', content, maxsplit=_INTRO_CHECK_MAX_LINES)

    # 「简介」标记只认文件头里的那几条：首章开始之后出现的「写在前面：」是正文里
    # 的小标题，不是简介声明，拿它报「有标记却没提取到」纯属误报。
    header_end = len(lines)
    for i, raw in enumerate(lines[:500]):
        if is_chapter_line_strict(_clean_line(raw)):
            header_end = i
            break

    for i, raw in enumerate(lines[:min(50, header_end)]):
        if _match_intro_marker(_clean_line(raw))[0]:
            info['has_marker'] = True
            info['marker_line'] = i + 1
            break

    info['start_line'] = _intro_section_start(lines) + 1
    intro = extract_intro_clean(lines)
    if intro == '无简介':
        if info['has_marker']:
            raw_chars = _intro_segment_chars(lines, info['start_line'] - 1)
            if raw_chars > _INTRO_MAX_CHARS:
                # extract_intro_clean 超上限整段判成正文，连「简介：」冒号后那句
                # 也一起丢了；这种情况不是定位失败，报「太长」才对得上实际。
                msg = ('简介段约 %d 字，超过 %d 字上限，被整段判成正文'
                       '（详情页显示的是正文预览）'
                       % (raw_chars, _INTRO_MAX_CHARS))
            else:
                msg = ('第 %d 行有「简介」标记，但没提取到内容（详情页会显示正文预览）'
                       % info['marker_line'])
            info['problems'].append({'level': 'warning', 'message': msg})
        return info

    text = intro_text_part(intro)
    info.update({
        'is_none': False,
        'length': len(intro),
        'text_length': len(text),
        'meta_hits': [kw for kw in _INTRO_META_HITS if kw in intro],
        'valid': is_valid_intro(intro),
    })
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    info['snippet'] = first_line[:80]

    if info['meta_hits']:
        info['problems'].append({
            'level': 'warning',
            'message': '简介里混进了元数据（%s），提取起点跑偏了'
                       % '、'.join(info['meta_hits']),
        })
    elif not info['valid']:
        info['problems'].append({
            'level': 'warning',
            'message': '简介没通过有效性校验（%s），详情页会降级成正文预览'
                       % _intro_invalid_reason(text),
        })

    if len(text) >= limit:
        info['problems'].append({
            'level': 'info',
            'message': '简介 %d 字，超过 %d 字提醒线，可能把正文开头一起吃进来了'
                       % (len(text), limit),
        })

    return info


def check_txt_health(file_path, checks=None, intro_too_long=None):
    """检测 TXT 文件的编码、换行符和真正的乱码问题。

    只报告会影响阅读的问题：编码错误、乱码、异常控制字符、混合换行符。
    已移除纯装饰性检测（超长行/空行统计、行尾空白、末尾换行、Unicode 行分隔符）。

    全角字母/数字是独立检测项（checks 里的 'fullwidth'）：只数 ０-９ 与 Ａ-Ｚａ-ｚ，
    不含全角标点符号。早先那版把符号也算进来，误报太多才被整个删掉；现在拆成可选项。
    """
    result = {
        'file_path': file_path,
        'filename': os.path.basename(file_path),
        'issues': [],
        'encoding': None,
        'encoding_info': None,
        'has_bom': False,
        'line_endings': None,
        'line_ending_info': None,
        'total_lines': 0,
        'empty_lines': 0,
        'suspicious_chars': [],
        'fullwidth': {},
        'fake_space': {},
        'traditional': {},
        'corner_quotes': {},
        'brackets': {},
        'structure': {},
        'separators': {},
        'intro': {},
        'trailing_whitespace': {'count': 0, 'total_lines': 0},
        'file_size': 0,
        'is_readable': True,
        'error': None,
        'score': 100,
    }

    try:
        if not os.path.exists(file_path):
            result['is_readable'] = False
            result['error'] = '文件不存在'
            return result

        if not os.path.isfile(file_path):
            result['is_readable'] = False
            result['error'] = '不是有效文件'
            return result

        result['file_size'] = os.path.getsize(file_path)

        with open(file_path, 'rb') as f:
            raw_data = f.read()

        encoding_info = _detect_text_encoding(raw_data)
        encoding = encoding_info['detected']
        result['encoding_info'] = encoding_info
        result['encoding'] = encoding
        result['has_bom'] = encoding_info['has_bom']

        line_info = _count_line_endings(raw_data, encoding)
        result['line_ending_info'] = line_info
        result['line_endings'] = line_info['line_endings']

        content = None
        try:
            if encoding_info['bom_type'] == 'utf-16-le':
                content = raw_data[2:].decode('utf-16-le')
            elif encoding_info['bom_type'] == 'utf-16-be':
                content = raw_data[2:].decode('utf-16-be')
            else:
                content = raw_data.decode(encoding)
        except UnicodeDecodeError:
            content = raw_data.decode(encoding, errors='replace')
            result['issues'].append(_issue(
                'encoding', 'error',
                f'文件按 {encoding} 解码时出现非法字符，已使用替换模式读取'
            ))

        if content.startswith('\ufeff'):
            content = content[1:]

        # 行数只做粗略统计（content.count 比 split 全量建列表快得多）
        total_lines = content.count('\n') + content.count('\r') + 1
        result['total_lines'] = total_lines

        if _want_check(checks, 'encoding'):
            if not encoding_info['is_utf8']:
                result['issues'].append(_issue(
                    'encoding', 'warning',
                    f'文件不是 UTF-8 编码，检测到 {encoding}，建议转换为 UTF-8'
                ))
            if encoding_info['has_bom']:
                result['issues'].append(_issue(
                    'encoding', 'info',
                    f'文件包含 {encoding_info["bom_type"]} BOM 头'
                ))

        # 换行符：只报真正需要修的（混合 / 旧 Mac CR），CRLF 与末尾换行属正常，不告警
        if _want_check(checks, 'line_endings'):
            if line_info['is_mixed']:
                result['issues'].append(_issue(
                    'line_endings', 'warning',
                    f'混合换行符：LF {line_info["lf"]} 个，CRLF {line_info["crlf"]} 个，CR {line_info["cr"]} 个'
                ))
            elif line_info['cr'] > 0:
                result['issues'].append(_issue(
                    'line_endings', 'warning',
                    f'使用了旧 Mac 换行符 CR（{line_info["cr"]} 个），建议统一为 LF'
                ))

        # 这段是全量正则扫描，最慢；没勾选「乱码与可疑字符」就整块跳过
        if _want_check(checks, 'suspicious'):
            # 单次扫描统计零宽/控制/空字符/替换字符/私用区字符
            scan_counter = Counter(SUSPICIOUS_SCAN_RE.findall(content))

            zero_width_names = {
                '\u200b': '零宽空格',
                '\u200c': '零宽非连接符',
                '\u200d': '零宽连接符',
                '\ufeff': '零宽不换行空格(BOM残留)',
            }

            null_count = scan_counter.get('\x00', 0)
            if null_count:
                result['suspicious_chars'].append({
                    'name': '空字符',
                    'code': 'NULL (0x00)',
                    'count': null_count,
                    'severity': 'error',
                    'description': '文件中的空白填充字符，可能导致阅读器显示异常',
                    'suggestion': '选择清理可疑字符修复'
                })

            replacement_count = scan_counter.get('\ufffd', 0)
            if replacement_count:
                result['suspicious_chars'].append({
                    'name': '乱码替换字符',
                    'code': 'U+FFFD',
                    'count': replacement_count,
                    'severity': 'error',
                    'description': '文件解码失败产生的替换符号，通常是编码不匹配导致',
                    'suggestion': '尝试用正确编码重新打开，或选择转换为 UTF-8 修复'
                })

            control_total = sum(
                n for c, n in scan_counter.items()
                if len(c) == 1 and ord(c) < 0x20 and c not in ('\t', '\n', '\r')
            )
            if control_total:
                codes = ', '.join(
                    '0x%02X' % ord(c) for c in scan_counter
                    if len(c) == 1 and ord(c) < 0x20 and c not in ('\t', '\n', '\r')
                )
                result['suspicious_chars'].append({
                    'name': '不可见控制字符',
                    'code': codes,
                    'count': control_total,
                    'severity': 'warning',
                    'description': '文件中的格式控制符号（如换页符、退格符等），可能造成排版错乱',
                    'suggestion': '选择清理可疑字符修复'
                })

            zw_names = {
                '\u200b': '零宽空格', '\u200c': '零宽非连接符',
                '\u200d': '零宽连接符', '\ufeff': '零宽不换行空格(BOM残留)',
            }
            zw_total = 0
            zw_parts = []
            for c in ('\u200b', '\u200c', '\u200d', '\ufeff'):
                n = scan_counter.get(c, 0)
                if n:
                    zw_total += n
                    zw_parts.append('%s\u00d7%d' % (zw_names[c], n))
            if zw_total:
                result['suspicious_chars'].append({
                    'name': '零宽隐形字符',
                    'code': ', '.join(zw_parts),
                    'count': zw_total,
                    'severity': 'warning',
                    'description': '肉眼不可见的字符，会干扰搜索/复制，通常是复制粘贴引入',
                    'suggestion': '选择清理可疑字符修复'
                })

            # 双重编码文件常被误判成 GBK/BIG5，按该编码解码会让乱码特征消失。
            # 此处用 UTF-8 容错解码再判一次，避免漏报。
            if not MOJIBAKE_RE.findall(content):
                try:
                    alt = raw_data.decode('utf-8', errors='ignore')
                except Exception:
                    alt = ''
                if MOJIBAKE_RE.findall(alt):
                    content = alt
                    result['issues'].append(_issue(
                        'encoding', 'warning',
                        '文件疑似被错误转码（双重编码），已按 UTF-8 重新读取以定位乱码'
                    ))

            mojibake_matches = MOJIBAKE_RE.findall(content)
            if mojibake_matches:
                result['suspicious_chars'].append({
                    'name': '典型乱码',
                    'code': '、'.join(_mojibake_label(x) for x in mojibake_matches[:5]),
                    'count': len(mojibake_matches),
                    'severity': 'error',
                    'description': '检测到锟斤拷、烫烫烫等常见编码转换乱码',
                    'suggestion': '尝试用正确编码重新打开；如无法恢复，可能需要原始文件'
                })

        # 全角字母/数字（口径对齐桌面脚本「检查全角字符.py」）。
        # 只统计 ０-９ 与 Ａ-Ｚａ-ｚ，全角标点/符号不算 —— 那些在中文排版里普遍存在。
        if _want_check(checks, 'fullwidth'):
            fw = _count_fullwidth_alnum(content)
            result['fullwidth'] = fw
            if fw['total']:
                detail = []
                if fw['letters']:
                    detail.append('字母 %d' % fw['letters'])
                if fw['digits']:
                    detail.append('数字 %d' % fw['digits'])
                result['issues'].append(_issue(
                    'fullwidth', 'info',
                    '含 %d 个全角字母/数字（%s）：%s'
                    % (fw['total'], '、'.join(detail), ''.join(fw['examples'][:8]))
                ))

        # 假空格：Tab 制表符（\t）。在编辑器和阅读器里宽度跟空格几乎一样，肉眼难分辨，
        # 但搜索空格搜不到它、对齐也不一致。行中 Tab 是真问题；行首 Tab 一般是缩进残留。
        if _want_check(checks, 'fake_space'):
            lead_tabs = 0
            mid_tabs = 0
            for line in content.split('\n'):
                stripped = line.lstrip('\t')
                n = len(line) - len(stripped)
                if n:
                    lead_tabs += n
                mid_tabs += stripped.count('\t')
            tab_total = lead_tabs + mid_tabs
            result['fake_space'] = {'total': tab_total, 'leading': lead_tabs, 'middle': mid_tabs}
            if mid_tabs:
                extra = '，另有行首缩进 Tab %d 个' % lead_tabs if lead_tabs else ''
                result['issues'].append(_issue(
                    'fake_space', 'warning',
                    '行中含 %d 个 Tab 字符（显示像空格的“假空格”，搜索空格搜不到）%s'
                    % (mid_tabs, extra)
                ))
            elif lead_tabs:
                result['issues'].append(_issue(
                    'fake_space', 'info',
                    '行首含 %d 个缩进 Tab 字符（显示像空格）' % lead_tabs
                ))

        # 繁体字残留：单字级转换对比 + 通用字白名单。
        # 字种多或次数多的才 warning（真混入繁体）；只撞到一两个通用字的 info。
        if _want_check(checks, 'traditional'):
            trad = _count_traditional_chars(content)
            result['traditional'] = trad
            if trad.get('unavailable'):
                result['issues'].append(_issue(
                    'traditional', 'info',
                    'zhconv 未安装，繁体字检测跳过（pip install zhconv 后可用）'
                ))
            elif trad['total']:
                level = 'warning' if (trad['kinds'] >= 5 or trad['total'] >= 50) else 'info'
                result['issues'].append(_issue(
                    'traditional', level,
                    '含 %d 个繁体字（%d 种：%s）'
                    % (trad['total'], trad['kinds'], ''.join(trad['examples'][:20]))
                ))

        # 方角引号「」『』：只报出现，不替换。简体中文本该用“”‘’，出现多为
        # 繁体/日文排版习惯或转码残留，交给使用者在编辑器里按需替换。
        if _want_check(checks, 'corner_quotes'):
            cq = _count_corner_quotes(content)
            result['corner_quotes'] = cq
            if cq['total']:
                detail = '、'.join(
                    '%s %d' % (ch, cq['counts'][ch])
                    for ch in CORNER_QUOTE_CHARS if cq['counts'][ch]
                )
                line_note = _format_line_numbers(cq['lines'])
                if cq['line_count'] > len(cq['lines']):
                    line_note += ' …（共 %d 行）' % cq['line_count']
                result['issues'].append(_issue(
                    'corner_quotes', 'warning',
                    '含 %d 个方角引号「」『』（%s），分布在 %d 行（行：%s）'
                    % (cq['total'], detail, cq['line_count'], line_note)
                ))

        # 符号未成对：引号 / 圆括号 / 书名号 / 方头括号 / 〔〕｛｝。正文里这些常跨行，
        # 按全文栈配对。只报告不扣分 —— 作者有意用单边引号、或者〔一〕〔二〕这类编号
        # 写法本身没错，扣分会把正常书压下去。
        if _want_check(checks, 'brackets'):
            br = _count_unpaired_brackets(content)
            result['brackets'] = br
            for pair, st in br.items():
                if st['balanced']:
                    continue
                parts = []
                if st['unclosed_count']:
                    parts.append('未闭合 %d 处（行：%s）' % (
                        st['unclosed_count'],
                        _format_line_numbers(st['unclosed_lines'])))
                if st['extra_close_count']:
                    parts.append('多余闭合 %d 处（行：%s）' % (
                        st['extra_close_count'],
                        _format_line_numbers(st['extra_close_lines'])))
                result['issues'].append(_issue(
                    'brackets', 'warning',
                    '%s 未成对：%s' % (pair, '；'.join(parts))
                ))

        # 分隔符残留：整行只有符号，看着像分隔线，但阅读页五类都不认，
        # 会原样显示成一串符号（'……-' '【……】' 这类手打混排最常见）。
        # 只报告不扣分 —— 出自作者手打，不是文件损坏。
        if _want_check(checks, 'separators'):
            sep = scan_separator_lines(content)
            result['separators'] = sep
            if sep['count']:
                first = sep['items'][0]['line'] if sep['items'] else 0
                result['issues'].append(_issue(
                    'separators', 'warning',
                    '分隔符残留 %d 行：整行只有符号，阅读页渲染不出分隔线，会原样显示%s'
                    % (sep['count'], '（首个在第 %d 行）' % first if first else '')
                ))

        # 简介提取自检：详情页那段简介是不是取对了。与 extract_intro_clean /
        # is_valid_intro 完全同源，只报告不自动修 —— 到底是改文件头还是改规则，
        # 得人工看一眼才知道。
        if _want_check(checks, 'intro'):
            intro_info = check_intro_extraction(content, too_long=intro_too_long)
            result['intro'] = intro_info
            for prob in intro_info['problems']:
                result['issues'].append(_issue('intro', prob['level'], prob['message']))

        # 评分：只对影响阅读的问题扣分，装饰性问题不参与计分
        score = 100
        has_encoding_error = any(
            i.get('level') == 'error' and i.get('category') == 'encoding'
            for i in result['issues']
        )
        if has_encoding_error:
            score -= 40
        elif not encoding_info['is_utf8']:
            score -= 15

        sev = {s.get('name'): s.get('severity') for s in result['suspicious_chars']}
        if sev.get('典型乱码') == 'error':
            score -= 30
        if sev.get('乱码替换字符') == 'error':
            score -= 30
        if sev.get('空字符') == 'error':
            score -= 30
        if sev.get('不可见控制字符'):
            score -= 5
        if sev.get('零宽隐形字符'):
            score -= 5

        if line_info['is_mixed'] or line_info['cr'] > 0:
            score -= 10

        result['score'] = max(0, min(100, score))

    except Exception as e:
        result['is_readable'] = False
        result['error'] = str(e)
        result['issues'].append(_issue('read_error', 'error', '读取失败：' + str(e)))
        result['score'] = 0

    return result


def fix_txt_file(file_path, fixes=None, create_backup=True):
    """修复 TXT 文件：编码、BOM、换行符、全角字符、可疑字符、行尾空白。"""
    if fixes is None:
        fix_set = {'encoding', 'bom', 'line_endings', 'suspicious_chars'}
    elif isinstance(fixes, dict):
        fix_set = set(fixes.keys())
        if fixes.get('line_endings'):
            fix_set.add('line_endings')
        if fixes.get('normalize_fullwidth'):
            fix_set.add('fullwidth')
    else:
        fix_set = set(fixes or [])

    result = {
        'success': False,
        'message': '',
        'backup_path': None,
        'changes': [],
        'source_encoding': None,
    }

    try:
        if not os.path.exists(file_path):
            result['message'] = '文件不存在'
            return result

        if create_backup:
            backup_path = file_path + '.backup_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            import shutil
            shutil.copy2(file_path, backup_path)
            result['backup_path'] = backup_path
            result['changes'].append('已创建备份：' + os.path.basename(backup_path))

        with open(file_path, 'rb') as f:
            raw_data = f.read()

        original_size = len(raw_data)
        enc_info = _detect_text_encoding(raw_data)
        source_encoding = enc_info['detected']
        result['source_encoding'] = source_encoding

        content = None
        try:
            if enc_info['bom_type'] == 'utf-16-le':
                content = raw_data[2:].decode('utf-16-le')
            elif enc_info['bom_type'] == 'utf-16-be':
                content = raw_data[2:].decode('utf-16-be')
            else:
                content = raw_data.decode(source_encoding)
        except UnicodeDecodeError:
            content = raw_data.decode(source_encoding, errors='replace')
            result['changes'].append('使用容错模式解码')

        if content.startswith('\ufeff'):
            content = content[1:]

        if ('bom' in fix_set or 'encoding' in fix_set) and enc_info['has_bom']:
            result['changes'].append('移除 BOM 头')

        if 'suspicious_chars' in fix_set or 'suspicious' in fix_set:
            original_content = content
            content = ZERO_WIDTH_RE.sub('', content)
            content = content.replace('\x00', '')
            if '\ufffd' in content:
                content = content.replace('\ufffd', '')
                result['changes'].append('移除替换字符')
            # 清理不可见控制字符（如 0x03 ETX）。
            # 保留 \t \n \r，它们是正常的制表符与换行符。
            control_before = len(CONTROL_RE.findall(content))
            if control_before:
                content = CONTROL_RE.sub('', content)
                result['changes'].append('移除 %d 个不可见控制字符' % control_before)
            # 清理私用区字符（常见于字体嵌入残留）
            private_before = len(PRIVATE_USE_RE.findall(content))
            if private_before:
                content = PRIVATE_USE_RE.sub('', content)
                result['changes'].append('移除 %d 个私用区字符' % private_before)
            if content != original_content:
                result['changes'].append('清理零宽/空字符等可疑字符')

        if 'fullwidth' in fix_set or 'normalize_fullwidth' in fix_set:
            original_content = content
            content = _convert_fullwidth_text(content)
            if content != original_content:
                result['changes'].append('全角字母/数字/空格/符号转为半角')

        if 'line_endings' in fix_set:
            original_content = content
            content = content.replace('\r\n', '\n').replace('\r', '\n')
            if content != original_content:
                result['changes'].append('换行符统一为 LF')

        if 'trailing_whitespace' in fix_set:
            original_content = content
            lines = content.split('\n')
            content = '\n'.join(line.rstrip() for line in lines)
            if content != original_content:
                result['changes'].append('移除行尾空白')

        if 'fake_space' in fix_set:
            original_content = content
            lines = content.split('\n')
            content = '\n'.join(
                line.lstrip('\t').replace('\t', ' ') for line in lines
            )
            if content != original_content:
                result['changes'].append('清理 Tab：行首缩进 Tab 移除，行中 Tab 转为半角空格')

        if 'traditional' in fix_set:
            # 繁体转简体：只转检出的非白名单繁体字（单字映射），
            # 白名单通用字（乾/瞭等）一律不动，乾隆、乾坤不受影响。
            # 已知风险：多音多义字（徵/征、乾/干）按单字映射转，古文引用
            # 需人工复核 —— 前端按钮上已提示。
            if _zh_hans_convert is None:
                result['changes'].append('zhconv 未安装，繁体转换跳过')
            else:
                trad = _count_traditional_chars(content)
                mapping = {}
                for ch in trad['counts']:
                    simplified = _zh_hans_convert(ch, 'zh-hans')
                    if simplified != ch:
                        mapping[ch] = simplified
                if mapping:
                    original_content = content
                    content = content.translate(str.maketrans(mapping))
                    if content != original_content:
                        result['changes'].append(
                            '繁体转简体：%d 种 %d 个（白名单通用字未动）'
                            % (len(mapping), trad['total']))

        if 'traditional_words' in fix_set:
            # 放心词表：词组级批量替换（拚命→拼命、瞭解→了解 等）。
            # 词表只收无歧义词，可以安全批量跑；多音字词（乾X/濛X）不进表。
            word_map = _load_traditional_word_fixes()
            if word_map:
                original_content = content
                hit_total = 0
                replaced = []
                for old, new in word_map.items():
                    n = content.count(old)
                    if n:
                        content = content.replace(old, new)
                        replaced.append('%s→%s×%d' % (old, new, n))
                        hit_total += n
                if content != original_content:
                    result['changes'].append(
                        '放心词表转换：%d 处（%s）' % (hit_total, '、'.join(replaced)))

        # 勾选 encoding/bom 时写回 UTF-8；否则尽量保留原编码
        if 'encoding' in fix_set or 'bom' in fix_set:
            write_encoding = 'utf-8'
        else:
            write_encoding = source_encoding
            if write_encoding == 'utf-8-sig':
                write_encoding = 'utf-8-sig'
            elif write_encoding not in ('utf-8', 'gbk', 'gb18030', 'big5', 'ascii', 'latin-1'):
                write_encoding = 'utf-8'

        tmp_path = file_path + '.tmp'
        with open(tmp_path, 'w', encoding=write_encoding, newline='\n') as f:
            f.write(content)
        os.replace(tmp_path, file_path)

        new_size = os.path.getsize(file_path)
        result['success'] = True
        result['message'] = '修复完成，文件大小：%d -> %d 字节' % (original_size, new_size)
        if write_encoding == 'utf-8' and source_encoding not in ('utf-8', 'utf-8-sig'):
            result['changes'].append('编码转换为 UTF-8')
        elif write_encoding == 'utf-8-sig':
            result['changes'].append('保留 UTF-8 BOM')
        return result

    except Exception as e:
        try:
            if os.path.exists(file_path + '.tmp'):
                os.remove(file_path + '.tmp')
        except Exception:
            pass
        result['message'] = '修复失败：' + str(e)
        return result


def _resolve_novel_path(file_path):
    """将路径解析到 NOVEL_DIR 内；非法或越界返回 None。"""
    if not file_path:
        return None
    try:
        raw = str(file_path)
        if os.path.isabs(raw):
            candidate = os.path.realpath(raw)
        else:
            candidate = safe_join(NOVEL_DIR, safe_basename(raw))
        return candidate if is_path_within(NOVEL_DIR, candidate) else None
    except (TypeError, ValueError):
        return None


def _resolve_txt_path(file_path):
    """解析并确保是 NOVEL_DIR 内的 .txt 文件。"""
    candidate = _resolve_novel_path(file_path)
    if candidate and os.path.splitext(candidate)[1].lower() == '.txt':
        return candidate
    return None


@app.route('/api/txt/health_check', methods=['POST'])
def api_txt_health_check():
    """检测单个 TXT 文件健康状态"""
    data = request.get_json(silent=True) or {}
    file_path = _resolve_txt_path(data.get('file_path', ''))

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不合法或不是 TXT 文件'})

    checks = data.get('checks') or None
    intro_too_long = _clamp_intro_too_long(data.get('intro_too_long'))
    result = check_txt_health(file_path, checks=checks, intro_too_long=intro_too_long)
    # 「重新检测」始终实检，不读缓存；检完把结果写回缓存
    cache = _check_cache_load()
    _cache_put(cache, 'health', _checks_signature(checks, intro_too_long), file_path, result)
    _check_cache_save(cache)
    return jsonify({'success': True, 'result': result})


def _txt_health_worker(args):
    """多进程体检的工作函数。

    必须放在模块顶层才能被 pickle；子进程 import 本模块时启动逻辑
    有 __main__ 保护，不会重复起 Flask 服务。
    返回 (file_path, result)，result 为 check_txt_health 的完整输出。
    """
    file_path, checks, intro_too_long = args
    return file_path, check_txt_health(file_path, checks=checks,
                                       intro_too_long=intro_too_long)


# 全量体检并行度：12 核机器设 6，留核给系统/编辑器/浏览器；
# 磁盘 IO 与进程间传结果有开销，核数打满收益反而持平。
TXT_HEALTH_SCAN_WORKERS = 6


# ==================== 检测结果缓存 ====================
# 目的：全量体检/章节检测经常连续跑（检 → 修一批 → 再验），
# 没改动的文件没必要重检。按 (kind, 参数签名, 文件) 缓存上次结果，
# 文件的 mtime/size 变了（包括被修复写回）就自动失效，无需手动管理。
# 存 data/check_cache.json，沿用本机版 JSON + 原子写惯例。

def _check_cache_load():
    data = load_json_file(CHECK_CACHE_FILE, {})
    return data if isinstance(data, dict) else {}


def _check_cache_save(cache):
    save_json_file(CHECK_CACHE_FILE, cache, indent=1)


def _checks_signature(checks, intro_too_long=None):
    """检测项组合作为缓存键的一部分：勾选不同不混用缓存。

    版本号用于检测逻辑升级后整体失效旧缓存（如新增检测项）。
    白名单文件的 mtime 也进签名：剑哥改白名单后，旧缓存结果自动失效重检。
    注意：缓存键用 '|' 拼接三段（kind|sig|path），签名内部不能出现 '|'，
    否则 _cache_prune 切段取路径时会切错、把条目全部误删。
    """
    try:
        wl_mtime = int(os.stat(TRADITIONAL_WHITELIST_FILE).st_mtime)
    except OSError:
        wl_mtime = 0
    items = sorted(set(checks)) if checks else []
    # 分隔符检测的字符集跟着阅读页规则走，规则一改旧结果就不可信；
    # 单独给这一项带规则版本号，只让它自己的缓存失效，不牵动其它检测项重扫。
    if not checks or 'separators' in items:
        items.append('separators@r%d' % _SEPARATOR_RULE_VERSION)
    # 简介自检同理：阈值/判定口径一改，旧结果就不可信；只失效它自己。
    # （全量勾选时 checks 为 None，签名里必须显式带上，否则旧缓存按 ALL 命中、
    #   新加的检测项永远不出结果。）「偏长」阈值可调，所以一起进签名。
    if not checks or 'intro' in items:
        items.append('intro@r%d:%d'
                     % (_INTRO_RULE_VERSION, _clamp_intro_too_long(intro_too_long)))
    return 'v3-%d-%s' % (wl_mtime, '-'.join(items) if items else 'ALL')


def _chapter_cache_signature(checks, rest_limit, rest_limits):
    """章节检测的参数签名：检测项 + 阈值参数都要进键，否则参数不同会拿到错缓存。"""
    return json.dumps({
        'v': 2,
        'checks': sorted(normalize_chapter_checks(checks)),
        'rest_limit': rest_limit,
        'rest_limits': rest_limits,
    }, ensure_ascii=False, sort_keys=True, default=str)


def _cache_get(cache, kind, sig, file_path):
    """缓存命中且文件没变（mtime/size 一致）才返回结果，否则 None。"""
    entry = cache.get('%s|%s|%s' % (kind, sig, file_path))
    if not isinstance(entry, dict):
        return None
    try:
        st = os.stat(file_path)
    except OSError:
        return None
    if entry.get('mtime') != st.st_mtime or entry.get('size') != st.st_size:
        return None
    return entry.get('result')


def _cache_put(cache, kind, sig, file_path, result):
    try:
        st = os.stat(file_path)
    except OSError:
        return
    cache['%s|%s|%s' % (kind, sig, file_path)] = {
        'mtime': st.st_mtime,
        'size': st.st_size,
        'checked_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'result': result,
    }


def _cache_prune(cache, valid_paths):
    """清掉书架上已不存在的书的缓存条目，防止 check_cache.json 无限膨胀。"""
    for key in [k for k in cache if k.split('|', 2)[-1] not in valid_paths]:
        del cache[key]


def run_txt_health_scan_all_task(task_id, checks=None, intro_too_long=None):
    """后台执行全量 TXT 健康检查（checks 为空则全项检测）。

    2026-12-10 改为多进程（ProcessPoolExecutor，6 workers）：
    5000+ 本约 9 分钟 → 2-3 分钟。进程池起不来或中途挂掉时，
    自动回退到原来的单线程串行扫描，功能不丢。
    """
    lock = _CrossProcessLock(TXT_HEALTH_SCAN_LOCK_FILE)
    if not lock.acquire():
        finish_background_task(task_id, error="另一项全库检测正在进行中，请等它完成后再试")
        return
    try:
        novel_map = {}
        for n in list(novel_data):
            fp = n.get('file_path')
            if fp and os.path.exists(fp):
                novel_map[fp] = n

        # 忽略列表：整本跳过（用户已认可的误报）。跳过的书不进结果、也不进缓存，
        # 缓存清理时顺带把它的旧条目删掉，取消忽略后会重新实检一次。
        ignore_keys = health_ignore_keys()
        ignored_count = 0
        if ignore_keys:
            for fp in list(novel_map):
                if _media_path_key(fp) in ignore_keys:
                    novel_map.pop(fp, None)
                    ignored_count += 1

        total = len(novel_map)
        update_background_task(task_id, total=total, current=0, message='正在检测 TXT 文件...')

        results = []
        checked = 0
        problem_count = 0
        last_progress = 0.0

        def count_result(file_path, result, novel):
            """汇总一本的结果：有问题才收进 results，并推进进度。"""
            nonlocal checked, problem_count
            checked += 1
            if result['issues'] or result['suspicious_chars'] or not result['is_readable']:
                problem_count += 1
                results.append({
                    'title': novel.get('title', os.path.basename(file_path)),
                    'file_path': file_path,
                    'filename': result['filename'],
                    'encoding': result['encoding'],
                    'has_bom': result['has_bom'],
                    'line_endings': result['line_endings'],
                    'total_lines': result['total_lines'],
                    'file_size': result['file_size'],
                    'issues': result['issues'],
                    'suspicious_chars': result['suspicious_chars'],
                    'fullwidth': result['fullwidth'],
                    'corner_quotes': result['corner_quotes'],
                    'traditional': result.get('traditional', {}),
                    'separators': result.get('separators', {}),
                    'intro': result.get('intro', {}),
                    'is_readable': result['is_readable'],
                    'error': result['error']
                })

        def push_progress(file_path):
            """进度节流：最多 0.2 秒推一次，避免几千本时前端刷爆。"""
            nonlocal last_progress
            now = time.time()
            if now - last_progress >= 0.2:
                last_progress = now
                update_background_task(
                    task_id,
                    current=checked,
                    message=f'检测中：{os.path.basename(file_path)[:30]}'
                )

        # 缓存：没改过的书直接用上次结果，只真正检测有变动的
        cache = _check_cache_load()
        health_sig = _checks_signature(checks, intro_too_long)
        todo_jobs = []
        cached_count = 0
        for fp, checks_i in [(fp, checks) for fp in novel_map]:
            hit = _cache_get(cache, 'health', health_sig, fp)
            if hit is not None:
                cached_count += 1
                count_result(fp, hit, novel_map[fp])
                push_progress(fp)
            else:
                todo_jobs.append((fp, checks_i, intro_too_long))
        if cached_count:
            update_background_task(
                task_id, current=checked,
                message=f'缓存命中 {cached_count} 本，检测改动文件 {len(todo_jobs)} 本...')

        jobs = todo_jobs
        done_paths = set()
        pool = None
        try:
            pool = concurrent.futures.ProcessPoolExecutor(
                max_workers=TXT_HEALTH_SCAN_WORKERS)
            futures = {pool.submit(_txt_health_worker, j): j[0] for j in jobs}
            for fut in concurrent.futures.as_completed(futures):
                file_path = futures[fut]
                novel = novel_map[file_path]
                try:
                    _, result = fut.result()
                except Exception:
                    # 单本失败（如文件在扫描期间被移动）按「读不了」计入，不中断全量
                    result = check_txt_health(file_path, checks=['encoding'])
                done_paths.add(file_path)
                count_result(file_path, result, novel)
                _cache_put(cache, 'health', health_sig, file_path, result)
                push_progress(file_path)
        except concurrent.futures.process.BrokenProcessPool:
            logger.warning("体检进程池异常中断，剩余 %d 本回退为串行扫描"
                           % (total - len(done_paths)))
        except OSError:
            # Windows 偶发 spawn 失败：整体回退串行
            logger.warning("体检进程池创建失败，回退为串行扫描")
        finally:
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)

        # 兜底：进程池没跑完的部分（或全部）用串行扫完
        remaining = [j for j in jobs if j[0] not in done_paths]
        for file_path, checks_i in remaining:
            novel = novel_map[file_path]
            result = check_txt_health(file_path, checks=checks_i)
            count_result(file_path, result, novel)
            _cache_put(cache, 'health', health_sig, file_path, result)
            push_progress(file_path)
        if remaining:
            update_background_task(task_id, current=checked,
                                   message=f'检测中：{os.path.basename(remaining[-1][0])[:30]}')

        _cache_prune(cache, set(novel_map))
        _check_cache_save(cache)

        def severity_score(item):
            score = 0
            for issue in item.get('issues', []):
                if issue['level'] == 'error':
                    score += 10
                elif issue['level'] == 'warning':
                    score += 5
            for sc in item.get('suspicious_chars', []):
                if sc['severity'] == 'error':
                    score += 20
                else:
                    score += 5
            return score

        results.sort(key=severity_score, reverse=True)
        finish_background_task(task_id, result={
            'success': True,
            'total_checked': checked,
            'ignored_count': ignored_count,
            'problem_count': problem_count,
            'results': results
        })
        logger.info(
            f"TXT 体检完成 - 检查 {checked} 个文件（缓存命中 {cached_count}, 实检 {len(jobs)}）, "
            f"忽略 {ignored_count}, 发现问题 {problem_count} 个"
        )
    except Exception as e:
        traceback.print_exc()
        finish_background_task(task_id, error=e)
    finally:
        lock.release()


@app.route('/api/txt/health_scan_all', methods=['POST'])
def api_txt_health_scan_all():
    # 同一时间只允许一个扫描任务，避免重复点击导致并发读取同一批文件
    existing = find_running_detection_task()
    if existing:
        return jsonify({
            'success': False,
            'duplicate': True,
            'task_id': existing,
            'message': '另一项全库检测正在进行中，请等它完成后再试',
        })

    data = request.get_json(silent=True) or {}
    checks = data.get('checks') or None
    intro_too_long = _clamp_intro_too_long(data.get('intro_too_long'))

    task_id = create_background_task('txt_health_scan_all', message='准备扫描 TXT 文件...')
    threading.Thread(
        target=run_txt_health_scan_all_task,
        args=(task_id, checks, intro_too_long),
        daemon=True
    ).start()
    return jsonify({'success': True, 'task_id': task_id})


# ==================== TXT 体检忽略列表 ====================
# 与另外三项检测（媒体 / 章节 / 重复）同一套做法：一份 json、按文件粒度、
# 路径指纹统一走 _media_path_key()、写前用 is_path_within() 校验目录。
# 故意不合并成一张表：四项的粒度不同（重复能忽略"某一对"，章节记"缺号 N 章"），
# 合并只会让"这本书在 A 检查里可以放过、在 B 检查里必须修"表达不出来。
HEALTH_IGNORE_FILE = os.path.join(DATA_DIR, 'health_ignore.json')


def load_health_ignore_list():
    """加载 TXT 体检忽略列表（保证返回 list）。"""
    data = load_json_file(HEALTH_IGNORE_FILE, [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get('file_path')]


def save_health_ignore_list(items):
    """保存 TXT 体检忽略列表。"""
    return save_json_file(HEALTH_IGNORE_FILE, list(items or []))


def health_ignore_keys():
    """忽略列表的路径指纹集合，扫描时用它跳文件。"""
    return {_media_path_key(item.get('file_path'))
            for item in load_health_ignore_list()}


@app.route('/api/txt/health_ignore/list')
def api_health_ignore_list():
    """忽略列表"""
    items = load_health_ignore_list()
    for item in items:
        item['title'] = item.get('title') or os.path.splitext(
            os.path.basename(item.get('file_path') or ''))[0]
    return jsonify({'success': True, 'ignore_list': items})


@app.route('/api/txt/health_ignore/add', methods=['POST'])
def api_health_ignore_add():
    """忽略某本书（以后全量体检直接跳过）"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()
    summary = str(data.get('summary', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    real_path = os.path.realpath(file_path)
    if not is_path_within(NOVEL_DIR, real_path):
        return jsonify({'success': False, 'message': '路径不合法'})

    items = load_health_ignore_list()
    key = _media_path_key(real_path)
    for item in items:
        if _media_path_key(item.get('file_path')) == key:
            return jsonify({'success': False, 'message': '已在忽略列表中'})

    items.append({
        'file_path': real_path,
        'title': os.path.splitext(os.path.basename(real_path))[0],
        'reason': reason,
        'summary': summary,        # 忽略时的体检结论，方便回头想起为什么忽略
        'added_at': datetime.now().isoformat(),
    })
    save_health_ignore_list(items)
    return jsonify({'success': True, 'message': '已加入忽略列表'})


@app.route('/api/txt/health_ignore/remove', methods=['POST'])
def api_health_ignore_remove():
    """取消忽略"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target = _media_path_key(file_path)
    items = load_health_ignore_list()
    save_health_ignore_list(
        [item for item in items if _media_path_key(item.get('file_path')) != target]
    )
    return jsonify({'success': True, 'message': '已取消忽略'})


@app.route('/api/txt/health_ignore/clear', methods=['POST'])
def api_health_ignore_clear():
    """清空忽略列表"""
    save_health_ignore_list([])
    return jsonify({'success': True, 'message': '已清空忽略列表'})


@app.route('/api/txt/health_ignore/update', methods=['POST'])
def api_health_ignore_update():
    """改忽略备注"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target = _media_path_key(file_path)
    items = load_health_ignore_list()
    found = False
    for item in items:
        if _media_path_key(item.get('file_path')) == target:
            item['reason'] = reason
            found = True
            break
    if not found:
        return jsonify({'success': False, 'message': '忽略项不存在'})

    save_health_ignore_list(items)
    return jsonify({'success': True, 'message': '备注已更新'})


@app.route('/api/txt/fix', methods=['POST'])
def api_txt_fix():
    data = request.get_json(silent=True) or {}
    file_path = _resolve_txt_path(data.get('file_path', ''))
    fixes = data.get('fixes') or ['encoding', 'bom', 'line_endings', 'suspicious_chars']
    create_backup = data.get('create_backup', True)

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不合法或不是 TXT 文件'})

    result = fix_txt_file(file_path, fixes, create_backup)
    return jsonify(result)


@app.route('/api/txt/fix_all', methods=['POST'])
def api_txt_fix_all():
    data = request.get_json(silent=True) or {}
    raw_paths = data.get('file_paths', [])
    if not isinstance(raw_paths, list):
        raw_paths = []
    fixes = data.get('fixes') or ['encoding', 'bom', 'line_endings', 'suspicious_chars']
    create_backup = data.get('create_backup', True)

    if not raw_paths:
        return jsonify({'success': False, 'message': '未指定要修复的文件'})

    results = []
    success_count = 0
    fail_count = 0

    for raw_path in raw_paths:
        file_path = _resolve_txt_path(raw_path)
        if not file_path:
            results.append({
                'file_path': str(raw_path),
                'filename': safe_basename(raw_path),
                'success': False,
                'message': '文件路径不合法或不是 TXT 文件',
                'changes': [],
                'backup_path': None
            })
            fail_count += 1
            continue

        result = fix_txt_file(file_path, fixes, create_backup)
        results.append({
            'file_path': file_path,
            'filename': os.path.basename(file_path),
            'success': result['success'],
            'message': result['message'],
            'changes': result.get('changes', []),
            'backup_path': result.get('backup_path')
        })

        if result['success']:
            success_count += 1
        else:
            fail_count += 1

    return jsonify({
        'success': True,
        'total': len(raw_paths),
        'success_count': success_count,
        'fail_count': fail_count,
        'results': results
    })


@app.route('/api/txt/backup_list', methods=['POST'])
def api_txt_backup_list():
    """获取文件的备份列表"""
    data = request.get_json(silent=True) or {}
    file_path = _resolve_txt_path(data.get('file_path', ''))

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不合法或不是 TXT 文件'})

    backups = []
    dir_path = os.path.dirname(file_path)
    base_name = os.path.basename(file_path)

    try:
        for f in os.listdir(dir_path):
            if f.startswith(base_name + '.backup_'):
                backup_path = os.path.join(dir_path, f)
                if not is_path_within(NOVEL_DIR, backup_path):
                    continue
                stat = os.stat(backup_path)
                backups.append({
                    'filename': f,
                    'path': backup_path,
                    'size': stat.st_size,
                    'created': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                })

        backups.sort(key=lambda x: x['created'], reverse=True)
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

    return jsonify({'success': True, 'backups': backups})


@app.route('/api/txt/restore_backup', methods=['POST'])
def api_txt_restore_backup():
    """从备份恢复文件"""
    data = request.get_json(silent=True) or {}
    backup_path = _resolve_novel_path(data.get('backup_path', ''))

    if not backup_path or not os.path.isfile(backup_path) or '.backup_' not in os.path.basename(backup_path):
        return jsonify({'success': False, 'message': '备份文件不存在或路径不合法'})

    original_path = os.path.realpath(backup_path.rsplit('.backup_', 1)[0])
    if not is_path_within(NOVEL_DIR, original_path) or os.path.splitext(original_path)[1].lower() != '.txt':
        return jsonify({'success': False, 'message': '原始文件路径不合法'})

    try:
        import shutil
        shutil.copy2(backup_path, original_path)
        return jsonify({'success': True, 'message': '恢复成功'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


CHAPTER_SCAN_LOCK_FILE = os.path.join(tempfile.gettempdir(), 'novel_manager_library_scan.lock')


def _novel_title_for_path(file_path):
    for novel in novel_data:
        if novel.get('file_path') == file_path:
            return novel.get('title') or os.path.basename(file_path)
    return os.path.basename(file_path)


# ==================== 章节检测忽略列表 ====================
# 和媒体检测的忽略列表分开存：那边忽略的是配图文件夹，这边忽略的整本书不做章节检测。
CHAPTER_IGNORE_FILE = os.path.join(DATA_DIR, 'chapter_ignore.json')


def load_chapter_ignore_list():
    """加载章节检测忽略列表（保证返回 list）。"""
    data = load_json_file(CHAPTER_IGNORE_FILE, [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get('file_path')]


def save_chapter_ignore_list(items):
    """保存章节检测忽略列表。"""
    return save_json_file(CHAPTER_IGNORE_FILE, list(items or []))


def chapter_ignore_keys():
    """忽略列表的路径指纹集合，扫描时用它跳文件。"""
    return {_media_path_key(item.get('file_path'))
            for item in load_chapter_ignore_list()}


@app.route('/api/txt/chapter_ignore/list')
def api_chapter_ignore_list():
    """忽略列表"""
    items = load_chapter_ignore_list()
    for item in items:
        item['title'] = item.get('title') or os.path.splitext(
            os.path.basename(item.get('file_path') or ''))[0]
    return jsonify({'success': True, 'ignore_list': items})


@app.route('/api/txt/chapter_ignore/add', methods=['POST'])
def api_chapter_ignore_add():
    """忽略某本书（以后全量检测直接跳过）"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()
    summary = str(data.get('summary', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    real_path = os.path.realpath(file_path)
    if not is_path_within(NOVEL_DIR, real_path):
        return jsonify({'success': False, 'message': '路径不合法'})

    items = load_chapter_ignore_list()
    key = _media_path_key(real_path)
    for item in items:
        if _media_path_key(item.get('file_path')) == key:
            return jsonify({'success': False, 'message': '已在忽略列表中'})

    items.append({
        'file_path': real_path,
        'title': os.path.splitext(os.path.basename(real_path))[0],
        'reason': reason,
        'summary': summary,          # 忽略时的检测结论，方便回头想起为什么忽略
        'added_at': datetime.now().isoformat(),
    })
    save_chapter_ignore_list(items)
    return jsonify({'success': True, 'message': '已加入忽略列表'})


@app.route('/api/txt/chapter_ignore/remove', methods=['POST'])
def api_chapter_ignore_remove():
    """取消忽略"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target = _media_path_key(file_path)
    items = load_chapter_ignore_list()
    save_chapter_ignore_list(
        [item for item in items if _media_path_key(item.get('file_path')) != target]
    )
    return jsonify({'success': True, 'message': '已取消忽略'})


@app.route('/api/txt/chapter_ignore/clear', methods=['POST'])
def api_chapter_ignore_clear():
    """清空忽略列表"""
    save_chapter_ignore_list([])
    return jsonify({'success': True, 'message': '已清空忽略列表'})


@app.route('/api/txt/chapter_ignore/update', methods=['POST'])
def api_chapter_ignore_update():
    """改忽略备注"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target = _media_path_key(file_path)
    items = load_chapter_ignore_list()
    found = False
    for item in items:
        if _media_path_key(item.get('file_path')) == target:
            item['reason'] = reason
            found = True
            break
    if not found:
        return jsonify({'success': False, 'message': '忽略项不存在'})

    save_chapter_ignore_list(items)
    return jsonify({'success': True, 'message': '备注已更新'})


@app.route('/api/txt/chapter_check', methods=['POST'])
def api_txt_chapter_check():
    """章节检测：单个文件（排版 / 缺号，按前端勾选的项目跑）"""
    data = request.get_json(silent=True) or {}
    file_path = _resolve_txt_path(data.get('file_path', ''))
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不合法或不是 TXT 文件'})

    opts = _clamp_layout_opts(data.get('chapter_layout'))
    checks = normalize_chapter_checks(data.get('checks'))
    result = check_chapter_layout(file_path, rest_limit=opts['rest_limit'],
                                  rest_limits=opts, checks=checks)
    # 「重新检测」始终实检，不读缓存；检完把结果写回缓存
    cache = _check_cache_load()
    _cache_put(cache, 'chapter',
               _chapter_cache_signature(checks, opts['rest_limit'], opts),
               file_path, result)
    _check_cache_save(cache)
    result['title'] = _novel_title_for_path(file_path)
    result['problem_count'] = len(result['problems'])
    result['missing_count'] = (result.get('missing') or {}).get('gap_count', 0)
    result['has_issue'] = bool(result['problem_count'] or result['missing_count'])
    return jsonify({'success': True, 'result': result})


def run_chapter_scan_all_task(task_id, rest_limit=None, checks=None, rest_limits=None):
    """后台执行全量章节检测（排版 + 缺号）。"""
    lock = _CrossProcessLock(CHAPTER_SCAN_LOCK_FILE)
    if not lock.acquire():
        finish_background_task(task_id, error="另一项全库检测正在进行中，请等它完成后再试")
        return
    try:
        all_novels = [
            n for n in list(novel_data)
            if n.get('file_path') and os.path.exists(n.get('file_path'))
        ]
        # 忽略列表里的书直接跳过：那些是确认过「不是问题」的误报
        ignore_keys = chapter_ignore_keys()
        novels = [n for n in all_novels
                  if _media_path_key(n.get('file_path')) not in ignore_keys]
        ignored_count = len(all_novels) - len(novels)
        total = len(novels)
        update_background_task(task_id, total=total, current=0,
                               message='正在检测章节...' if not ignored_count
                               else f'正在检测章节（跳过忽略 {ignored_count} 本）...')

        results = []
        checked = 0
        problem_count = 0
        missing_count = 0
        last_progress = 0.0

        def count_row(file_path, row, novel):
            """汇总一本的章节检测结果（缓存命中与实检共用）。"""
            nonlocal checked, problem_count, missing_count
            checked += 1
            row['problem_count'] = len(row['problems'])
            row['missing_count'] = (row.get('missing') or {}).get('gap_count', 0)
            row['has_issue'] = bool(row['problem_count'] or row['missing_count'])
            if row['has_issue'] or not row['is_readable']:
                problem_count += 1
                missing_count += row['missing_count']
                row['title'] = novel.get('title') or os.path.basename(file_path)
                results.append(row)

        def push_progress(file_path):
            nonlocal last_progress
            now = time.time()
            if now - last_progress >= 0.2:
                last_progress = now
                update_background_task(
                    task_id,
                    current=checked,
                    message=f'检测中：{os.path.basename(file_path)[:30]}'
                )

        # 缓存：没改过的书直接用上次结果（参数签名含检测项 + 阈值）
        cache = _check_cache_load()
        chapter_sig = _chapter_cache_signature(checks, rest_limit, rest_limits)
        todo_paths = []
        cached_count = 0
        for novel in novels:
            file_path = novel.get('file_path')
            hit = _cache_get(cache, 'chapter', chapter_sig, file_path)
            if hit is not None:
                cached_count += 1
                count_row(file_path, hit, novel)
                push_progress(file_path)
            else:
                todo_paths.append(file_path)
        if cached_count:
            update_background_task(
                task_id, current=checked,
                message=f'缓存命中 {cached_count} 本，检测改动文件 {len(todo_paths)} 本...')

        for novel in novels:
            file_path = novel.get('file_path')
            if file_path not in todo_paths:
                continue
            row = check_chapter_layout(file_path, rest_limit=rest_limit,
                                       rest_limits=rest_limits, checks=checks)
            count_row(file_path, row, novel)
            _cache_put(cache, 'chapter', chapter_sig, file_path, row)
            push_progress(file_path)

        _cache_prune(cache, {n.get('file_path') for n in novels})
        _check_cache_save(cache)

        results.sort(key=lambda x: (x.get('missing_count') or 0,
                                    len(x.get('problems') or [])), reverse=True)
        finish_background_task(task_id, result={
            'success': True,
            'total_checked': checked,
            'problem_count': problem_count,
            'missing_count': missing_count,
            'ignored_count': ignored_count,
            'checks': normalize_chapter_checks(checks),
            'results': results
        })
        logger.info(f"章节检测完成 - 检查 {checked} 个文件（跳过忽略 {ignored_count} 本）, "
                    f"发现异常 {problem_count} 个, 缺号 {missing_count} 章")

    except Exception as e:
        traceback.print_exc()
        finish_background_task(task_id, error=e)
    finally:
        lock.release()


@app.route('/api/txt/chapter_scan_all', methods=['POST'])
def api_txt_chapter_scan_all():
    existing = find_running_detection_task()
    if existing:
        return jsonify({
            'success': False,
            'duplicate': True,
            'task_id': existing,
            'message': '章节检测正在进行中，请勿重复点击',
        })

    data = request.get_json(silent=True) or {}
    opts = _clamp_layout_opts(data.get('chapter_layout'))
    checks = normalize_chapter_checks(data.get('checks'))

    task_id = create_background_task('chapter_scan_all', message='准备检测章节...')
    threading.Thread(
        target=run_chapter_scan_all_task,
        args=(task_id, opts['rest_limit'], checks, opts),
        daemon=True
    ).start()
    return jsonify({'success': True, 'task_id': task_id})



@app.route('/txt_health')
def txt_health_page():
    """TXT 体检页面"""
    return render_template('txt_health.html', novel_data=novel_data)


@app.route('/chapter_check')
def chapter_check_page():
    """章节检测页面：排版（标题正文同行）+ 序号连续性（缺号/重号），检测项可勾选"""
    return render_template('chapter_check.html', novel_data=novel_data)


# ===================== 重复书检测（段落指纹） =====================
# 思路：不比「意思像不像」，只比「有没有整段一字不差」。
#   切段 → 去掉全部标点空白 → 段落算 crc32 → 倒排索引 → 算双向覆盖率
# 只统计完全相同的段落，所以不会把「同题材」误判成同一本；
# 必须双向覆盖率都高才算改名，否则「小书被大书收录」也会被当成重复。
DUP_SCAN_LOCK_FILE = os.path.join(tempfile.gettempdir(), 'novel_manager_library_scan.lock')
# ==================== 重复检测忽略列表 ====================
# 和章节检测的忽略列表分开存：这边忽略的整本书不参与段落指纹比对。
DUP_IGNORE_FILE = os.path.join(DATA_DIR, 'dup_ignore.json')


def load_dup_ignore_list():
    """加载重复检测忽略列表（保证返回 list）。"""
    data = load_json_file(DUP_IGNORE_FILE, [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get('file_path')]


def save_dup_ignore_list(items):
    """保存重复检测忽略列表。"""
    return save_json_file(DUP_IGNORE_FILE, list(items or []))


def dup_ignore_keys():
    """忽略列表的路径指纹集合，扫描时用它跳文件。"""
    return {_media_path_key(item.get('file_path'))
            for item in load_dup_ignore_list()}


@app.route('/api/dup/ignore/list')
def api_dup_ignore_list():
    """忽略列表"""
    items = load_dup_ignore_list()
    for item in items:
        item['title'] = item.get('title') or os.path.splitext(
            os.path.basename(item.get('file_path') or ''))[0]
    return jsonify({'success': True, 'ignore_list': items})


@app.route('/api/dup/ignore/add', methods=['POST'])
def api_dup_ignore_add():
    """忽略某本书（以后重复检测直接跳过）"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    reason = str(data.get('reason', '') or '').strip()
    title = str(data.get('title', '') or '').strip()

    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    real_path = os.path.realpath(file_path)
    if not is_path_within(NOVEL_DIR, real_path):
        return jsonify({'success': False, 'message': '路径不合法'})

    items = load_dup_ignore_list()
    key = _media_path_key(real_path)
    for item in items:
        if _media_path_key(item.get('file_path')) == key:
            return jsonify({'success': False, 'message': '已在忽略列表中'})

    items.append({
        'file_path': real_path,
        'title': title or os.path.splitext(os.path.basename(real_path))[0],
        'reason': reason,            # 为什么忽略：比如「正版原书」「已知误判」
        'added_at': datetime.now().isoformat(),
    })
    save_dup_ignore_list(items)
    return jsonify({'success': True, 'message': '已加入忽略列表'})


@app.route('/api/dup/ignore/remove', methods=['POST'])
def api_dup_ignore_remove():
    """取消忽略"""
    data = request.get_json(silent=True) or {}
    file_path = str(data.get('file_path', '') or '').strip()
    if not file_path:
        return jsonify({'success': False, 'message': '文件路径不能为空'})

    target = _media_path_key(file_path)
    items = load_dup_ignore_list()
    save_dup_ignore_list(
        [item for item in items if _media_path_key(item.get('file_path')) != target]
    )
    return jsonify({'success': True, 'message': '已取消忽略'})


@app.route('/api/dup/ignore/clear', methods=['POST'])
def api_dup_ignore_clear():
    """清空忽略列表"""
    save_dup_ignore_list([])
    return jsonify({'success': True, 'message': '已清空忽略列表'})


_DUP_META_LINE_RE = re.compile(r'^\s*(书名|作者|简介|标签|链接|封面|内容简介|文案|状态|自序)\s*[:：]')
_DUP_HAN_RE = re.compile(r'[^\u4e00-\u9fff]')
_DUP_CHAP_PREFIX_RE = re.compile(r'^第[0-9一二三四五六七八九十百千零两]+[章节回话][·\.、:：\-—]?')
_DUP_MAX_BOOKS_PER_PARA = 30   # 一段出现在超过这么多本书里，说明是套话模板，丢弃


def _dup_read_text(file_path):
    """读文本；先按 UTF-8，失败再让 chardet 猜。"""
    with open(file_path, 'rb') as f:
        raw = f.read()
    for enc in ('utf-8-sig', 'utf-8'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    guess = chardet.detect(raw[:200000]).get('encoding') or 'gbk'
    try:
        return raw.decode(guess, errors='replace')
    except (LookupError, UnicodeDecodeError):
        return raw.decode('utf-8', errors='replace')


def _dup_para_hashes(file_path, min_len=12):
    """返回该书的段落指纹集合。段落 = 去掉标点空白后的纯汉字串。"""
    try:
        text = _dup_read_text(file_path)
    except Exception:
        return None
    lines = text.splitlines()
    # 头部元数据区（书名/作者/链接…）不参与比对，否则同名书会假阳性
    meta_hits = 0
    start = 0
    for i, line in enumerate(lines[:40]):
        if _DUP_META_LINE_RE.match(line):
            meta_hits += 1
            start = i + 1
    if meta_hits >= 2:
        lines = lines[start:]

    hashes = set()
    for line in lines:
        s = re.sub(r'[\s\u3000]+', '', line)
        s = _DUP_CHAP_PREFIX_RE.sub('', s)
        s = _DUP_HAN_RE.sub('', s)
        if min_len <= len(s) <= 2000:
            hashes.add(zlib.crc32(s.encode('utf-8')))
    return hashes or None


def _dup_classify(cover_a, cover_b, shared):
    """把一对书归到四档里，前端按这个筛。"""
    lo, hi = min(cover_a, cover_b), max(cover_a, cover_b)
    if lo >= 0.70:
        return 'rename'      # 双向都高：换书名/作者/标点，正文没动
    if hi >= 0.75 and lo < 0.45:
        return 'contain'     # 单向高：增补版、分卷、合集
    if hi >= 0.65 or shared >= 200:
        return 'rewrite'     # 一边覆盖够多、或共享段数够多：改写、扩写或续写
    return 'weak'            # 共享很少：大概率只是同题材用词相近


def _dup_para_worker(args):
    """重复检测多进程工作函数：算一本书的段落指纹。

    返回 (path, hashes)。hashes 为 None 表示文件读不了，与串行版行为一致。
    """
    file_path, min_len = args
    return file_path, _dup_para_hashes(file_path, min_len=min_len)


def run_dup_scan_task(task_id, min_paras=12):
    """后台执行全量重复检测。"""
    lock = _CrossProcessLock(DUP_SCAN_LOCK_FILE)
    if not lock.acquire():
        finish_background_task(task_id, error="另一项全库检测正在进行中，请等它完成后再试")
        return
    started = time.time()
    try:
        ignore = dup_ignore_keys()
        novels = [
            n for n in list(novel_data)
            if n.get('file_path') and os.path.exists(n.get('file_path'))
        ]
        ignored_count = 0
        if ignore:
            kept = []
            for n in novels:
                if _media_path_key(n.get('file_path')) in ignore:
                    ignored_count += 1
                else:
                    kept.append(n)
            novels = kept
        total = len(novels)
        update_background_task(task_id, total=total, current=0, message='正在提取段落指纹...')

        items = []                      # [{title, path, n}]
        # 段落 -> 书序号，两段式存：绝大多数段落只出现在一本书里，先只存一个 int；
        # 真撞段了（全库仅 3.8 万条）才升级成 list。以前无脑给每段建 list，
        # 1118 万段落时白扔 600 MB 的 list 对象 + 1 GB 尾部空间，峰值干到 2.8 GB。
        para_first = {}                 # 段落指纹 -> 首次出现的书序号
        para_more = {}                  # 段落指纹 -> [书序号...]（只在 >=2 本时存在）
        last_progress = 0.0

        def absorb(path, hashes, title):
            """把一本书的指纹并进 items / para_first / para_more（串行回退与并行共用）。"""
            if hashes:
                idx = len(items)
                items.append({
                    'title': title,
                    'path': path,
                    'n': len(hashes),
                })
                for h in hashes:
                    first = para_first.get(h)
                    if first is None:
                        para_first[h] = idx
                        continue
                    lst = para_more.get(h)
                    if lst is None:
                        para_more[h] = [first, idx]
                    else:
                        lst.append(idx)   # 每本书的指纹是 set，同一本不会重复进来

        def push_progress(i):
            nonlocal last_progress
            now = time.time()
            if now - last_progress >= 0.2:
                last_progress = now
                update_background_task(task_id, current=i,
                                       message=f'提取段落指纹：{i}/{total}')

        # 指纹提取是纯「读文件 + 哈希」，多进程 6 workers（2026-12-10，实测 3 倍）。
        # 进程池挂掉自动回退串行，已算完的书不重算。
        novel_map = {n.get('file_path'): n for n in novels}
        jobs = [(fp, min_paras) for fp in novel_map]
        done_paths = set()
        pool = None
        try:
            pool = concurrent.futures.ProcessPoolExecutor(
                max_workers=TXT_HEALTH_SCAN_WORKERS)
            futures = {pool.submit(_dup_para_worker, j): j[0] for j in jobs}
            for fut in concurrent.futures.as_completed(futures):
                path = futures[fut]
                novel = novel_map[path]
                try:
                    _, hashes = fut.result()
                except Exception:
                    hashes = _dup_para_hashes(path, min_len=min_paras)
                done_paths.add(path)
                absorb(path, hashes, novel.get('title') or os.path.basename(path))
                push_progress(len(done_paths))
        except concurrent.futures.process.BrokenProcessPool:
            logger.warning("重复检测进程池异常中断，剩余 %d 本回退为串行提取"
                           % (total - len(done_paths)))
        except OSError:
            logger.warning("重复检测进程池创建失败，回退为串行提取")
        finally:
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)

        for i, (path, min_len_i) in enumerate([j for j in jobs if j[0] not in done_paths], 1):
            novel = novel_map[path]
            hashes = _dup_para_hashes(path, min_len=min_len_i)
            absorb(path, hashes, novel.get('title') or os.path.basename(path))
            push_progress(len(done_paths) + i)
        update_background_task(task_id, current=total,
                               message=f'提取段落指纹：{total}/{total}')

        # 只留跨书出现的段落；出现太广的当套话丢掉
        shared_paras = {
            h: lst for h, lst in para_more.items()
            if 2 <= len(lst) <= _DUP_MAX_BOOKS_PER_PARA
        }
        # 单本段落表到这里没用了，早点放掉，别和后面的 pair_counts 抢内存
        del para_first, para_more

        update_background_task(
            task_id, current=total,
            message=f'比对中：跨书共享段落 {len(shared_paras)} 条'
        )

        pair_counts = Counter()
        for lst in shared_paras.values():
            for a in range(len(lst)):
                for b in range(a + 1, len(lst)):
                    pair_counts[(lst[a], lst[b])] += 1

        pairs = []
        for (a, b), shared in pair_counts.items():
            na, nb = items[a]['n'], items[b]['n']
            cover_a = shared / na
            cover_b = shared / nb
            if max(cover_a, cover_b) < 0.15:
                continue
            pairs.append({
                'a': a, 'b': b,
                'shared': shared,
                'cover_a': round(cover_a, 4),
                'cover_b': round(cover_b, 4),
                'kind': _dup_classify(cover_a, cover_b, shared),
            })
        pairs.sort(key=lambda p: -max(p['cover_a'], p['cover_b']))

        # 并查集聚类：只合并双向都够高的，避免「小书被大书收录」也算成群
        parent = list(range(len(items)))

        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for p in pairs:
            if min(p['cover_a'], p['cover_b']) >= 0.45:
                ra, rb = _find(p['a']), _find(p['b'])
                if ra != rb:
                    parent[rb] = ra

        buckets = defaultdict(list)
        for p in pairs:
            if min(p['cover_a'], p['cover_b']) < 0.45:
                continue
            buckets[_find(p['a'])].append(p)

        groups = []
        for _root, gp in buckets.items():
            members = set()
            for p in gp:
                members.add(p['a'])
                members.add(p['b'])
            if len(members) < 2:
                continue
            book_list = []
            for idx in members:
                best = max(
                    (max(p['cover_a'], p['cover_b']) for p in gp if idx in (p['a'], p['b'])),
                    default=0
                )
                book_list.append({
                    'title': items[idx]['title'],
                    'path': items[idx]['path'],
                    'paras': items[idx]['n'],
                    'best': round(best, 4),
                })
            book_list.sort(key=lambda x: -x['paras'])
            groups.append({'books': book_list, 'top': book_list[0]['best']})
        groups.sort(key=lambda g: (-len(g['books']), -g['top']))

        stat = Counter(p['kind'] for p in pairs)
        elapsed = round(time.time() - started, 1)
        finish_background_task(task_id, result={
            'success': True,
            'total_books': total,
            'ignored_count': ignored_count,
            'scanned_books': len(items),
            'shared_paras': len(shared_paras),
            'elapsed': elapsed,
            'pairs': [
                {
                    'kind': p['kind'],
                    'shared': p['shared'],
                    'cover_a': p['cover_a'],
                    'cover_b': p['cover_b'],
                    'a_title': items[p['a']]['title'],
                    'a_path': items[p['a']]['path'],
                    'a_paras': items[p['a']]['n'],
                    'b_title': items[p['b']]['title'],
                    'b_path': items[p['b']]['path'],
                    'b_paras': items[p['b']]['n'],
                }
                for p in pairs
            ],
            'groups': groups,
            'stat': {
                'rename': stat.get('rename', 0),
                'contain': stat.get('contain', 0),
                'rewrite': stat.get('rewrite', 0),
                'weak': stat.get('weak', 0),
            },
        })
        logger.info(
            f"重复检测完成 - 扫描 {len(items)} 本，检出 {len(pairs)} 对 / {len(groups)} 组，"
            f"耗时 {elapsed}s"
        )
    except Exception as e:
        traceback.print_exc()
        finish_background_task(task_id, error=e)
    finally:
        lock.release()


@app.route('/api/dup/scan_all', methods=['POST'])
def api_dup_scan_all():
    """启动重复检测。同一时间只允许一个任务，避免重复点击并发读同一批文件。"""
    existing = find_running_detection_task()
    if existing:
        return jsonify({
            'success': False,
            'duplicate': True,
            'task_id': existing,
            'message': '另一项全库检测正在进行中，请等它完成后再试',
        })

    data = request.get_json(silent=True) or {}
    try:
        min_paras = int(data.get('min_paras') or 12)
    except (TypeError, ValueError):
        min_paras = 12
    min_paras = max(3, min(min_paras, 200))

    task_id = create_background_task('dup_scan_all', message='准备检测重复书...')
    threading.Thread(
        target=run_dup_scan_task,
        args=(task_id, min_paras),
        daemon=True
    ).start()
    return jsonify({'success': True, 'task_id': task_id})


@app.route('/dup_detect')
def dup_detect_page():
    """重复书检测页面：找出改书名/改作者后重新发布的书。"""
    return render_template('dup_detect.html', novel_data=novel_data)


# ===================== 托盘 =====================
import threading
import webbrowser
import socket
from pystray import Icon, Menu, MenuItem
from PIL import Image, ImageDraw


single_instance_socket = None


def get_app_url():
    """根据当前配置生成访问地址（0.0.0.0 时仍使用 127.0.0.1 打开浏览器）。"""
    host = str(CONFIG.get('app_host', '127.0.0.1') or '127.0.0.1')
    if host in ('0.0.0.0', '::'):
        host = '127.0.0.1'
    try:
        port = int(CONFIG.get('app_port', 5000))
    except (TypeError, ValueError):
        port = 5000
    return f"http://{host}:{port}"


def is_running():
    if CONFIG.get('debug_mode', False):
        return False
    
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.2)
        res = s.connect_ex(('127.0.0.1', 49999))
        s.close()
        return res == 0
    except Exception:
        return False


def single_instance():
    global single_instance_socket
    
    if CONFIG.get('debug_mode', False):
        print("🔧 调试模式：跳过单实例检测")
        return
    
    if is_running():
        webbrowser.open(get_app_url())
        os._exit(0)
    
    def lock():
        global single_instance_socket
        try:
            single_instance_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            single_instance_socket.bind(('127.0.0.1', 49999))
            single_instance_socket.listen(1)
        except Exception:
            pass
    
    threading.Thread(target=lock, daemon=True).start()


def create_icon():
    icon_path = os.path.join(os.path.dirname(__file__), "static", "images/novel-icon.png")
    try:
        return Image.open(icon_path)
    except Exception:
        img = Image.new("RGB", (64, 64), (20, 30, 40))
        draw = ImageDraw.Draw(img)
        draw.ellipse((16, 16, 48, 48), fill=(66, 133, 244))
        return img


def open_web():
    webbrowser.open(get_app_url())


def open_novel_directory():
    try:
        novel_dir = CONFIG.get('novel_dir', '')
        if novel_dir and os.path.exists(novel_dir):
            if sys.platform == 'win32':
                os.startfile(novel_dir)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', novel_dir])
            else:
                subprocess.Popen(['xdg-open', novel_dir])
            print(f"✅ 已打开小说目录: {novel_dir}")
        else:
            print(f"❌ 小说目录不存在: {novel_dir}")
    except Exception as e:
        print(f"❌ 打开小说目录失败: {e}")


def open_app_directory():
    try:
        app_dir = os.path.dirname(__file__)
        if os.path.exists(app_dir):
            if sys.platform == 'win32':
                os.startfile(app_dir)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', app_dir])
            else:
                subprocess.Popen(['xdg-open', app_dir])
            print(f"✅ 已打开程序目录: {app_dir}")
        else:
            print(f"❌ 程序目录不存在: {app_dir}")
    except Exception as e:
        print(f"❌ 打开程序目录失败: {e}")


def open_emoji_editor():
    try:
        script_path = os.path.join(os.path.dirname(__file__), "emoji_editor_v2.py")
        mapping_path = os.path.join(os.path.dirname(__file__), "data", "image_mapping.json")
        emojis_folder = os.path.join(os.path.dirname(__file__), "static", "emojis")
        
        if os.path.exists(script_path):
            subprocess.Popen(
                [sys.executable, script_path, mapping_path, emojis_folder],
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
        else:
            bat_path = os.path.join(os.path.dirname(__file__), "启动表情映射编辑器.bat")
            if os.path.exists(bat_path):
                subprocess.Popen(
                    [bat_path],
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
                    shell=True
                )
            else:
                print(f"❌ 找不到 emoji 编辑器: {script_path}")
    except Exception as e:
        print(f"❌ 启动 emoji 编辑器失败: {e}")


def quit_app(icon, item):
    icon.stop()
    os._exit(0)


def restart_app(icon, item):
    icon.stop()
    subprocess.Popen([sys.executable] + sys.argv)
    os._exit(0)


def run_tray():
    if CONFIG.get('debug_mode', False):
        if os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
            print("🔧 调试模式：子进程，不启动托盘")
            return
        print("🔧 调试模式：主进程，启动托盘")
    
    single_instance()

    def make_callback(callback):
        def wrapper(icon, item):
            return callback(icon, item)
        return wrapper
    
    def make_simple_callback(callback):
        def wrapper(icon, item):
            return callback()
        return wrapper

    menu = Menu(
        MenuItem("📖 打开小说管理", make_simple_callback(open_web), default=True),
        Menu.SEPARATOR,
        MenuItem("📁 打开小说目录", make_simple_callback(open_novel_directory)),
        MenuItem("📂 打开程序目录", make_simple_callback(open_app_directory)),
        Menu.SEPARATOR,
        MenuItem("😊 打开emoji编辑器", make_simple_callback(open_emoji_editor)),
        Menu.SEPARATOR,
        MenuItem("🔄 重启程序", make_callback(restart_app)),
        MenuItem("❌ 退出程序", make_callback(quit_app))
    )

    icon = Icon(
        name="小说管理器",
        icon=create_icon(),
        title="小说管理工具\n左键打开界面 | 右键显示菜单",
        menu=menu
    )

    def on_left_click(icon, item):
        open_web()
    
    def on_right_click(icon, item):
        pass
    
    icon.on_left_click = on_left_click
    icon.on_right_click = on_right_click
    
    print("\n" + "=" * 50)
    print("📌 小说管理器已启动")
    print("📌 左键单击托盘图标打开界面")
    print("📌 右键单击托盘图标显示菜单")
    print("=" * 50 + "\n")
    
    icon.run()


# ==================== 初始化书库体检 core ====================
def _init_audit_core():
    """把主程序的运行时依赖注入 core，供薄壳路由转发到集中管理的检测模块。"""
    if audit_core is None:
        return
    import core.tasks as _t
    audit_core.init({
        'get_novel_data': lambda: novel_data,
        'get_novel_dir': lambda: NOVEL_DIR,
        'get_data_dir': lambda: DATA_DIR,
        'load_json_file': load_json_file,
        'save_json_file': save_json_file,
        'is_path_within': is_path_within,
        'detect_text_encoding': detect_encoding,
        'get_file_hash': get_file_hash,
        'read_text_for_fingerprint': read_text_for_fingerprint,
        'read_file_with_encoding': read_file_with_encoding,
        'get_image_folder_for_novel': get_image_folder_for_novel,
        'safe_join': safe_join,
        'create_task': _t.create,
        'update_task': _t.update,
        'find_running_task': _t.find_running,
    })
    for _m in ('media', 'text', 'dup'):
        try:
            __import__('core.' + _m, fromlist=['_bind'])._bind()
        except Exception as _e:
            print(f"⚠️ 书库体检 {_m} 模块绑定失败：{_e}")
    print("✅ 书库体检 core 初始化完成")


_init_audit_core()


# ==================== 主入口 ====================
if __name__ == '__main__':
    is_reloader = os.environ.get('WERKZEUG_RUN_MAIN') == 'true'
    
    print()
    cprint("╔" + "═" * 58 + "╗", 'CYAN', bold=True)
    cprint("║" + " " * 18 + "📚 小说管理系统 v2.0" + " " * 18 + "║", 'CYAN', bold=True)
    cprint("╠" + "═" * 58 + "╣", 'CYAN', bold=True)
    
    if CONFIG.get('debug_mode', False):
        cprint("║" + " 🔧 运行模式: 调试模式 (DEBUG)" + " " * 28 + "║", 'WARNING', bold=True)
    else:
        cprint("║" + " 🚀 运行模式: 生产模式 (PRODUCTION)" + " " * 24 + "║", 'GREEN', bold=True)
    
    cprint("╠" + "═" * 58 + "╣", 'CYAN', bold=True)
    cprint(f"║ 📁 小说目录: {CONFIG['novel_dir'][:40]}{'...' if len(CONFIG['novel_dir']) > 40 else ''}", 'BLUE')
    cprint(f"║ 🌐 服务地址: http://{CONFIG.get('app_host', '127.0.0.1')}:{CONFIG.get('app_port', 5000)}", 'BLUE')
    cprint(f"║ 💾 缓存文件: {CACHE_FILE}", 'BLUE')
    cprint(f"║ 📋 日志文件: {LOG_FILE}", 'BLUE')
    
    if os.path.exists(CACHE_FILE):
        cache_size = os.path.getsize(CACHE_FILE) / 1024 / 1024
        cprint(f"║ 💿 缓存大小: {cache_size:.2f} MB ({len(novel_data)} 本小说)", 'GREEN')
    else:
        cprint(f"║ 💿 缓存状态: 无缓存 (首次运行)", 'WARNING')
    
    cprint("╚" + "═" * 58 + "╝", 'CYAN', bold=True)
    print()
    
    if CONFIG.get('debug_mode', False):
        if is_reloader:
            print("🔧 调试模式：子进程启动，加载缓存...")
            check_interrupted_scan()
            load_cache()
        
        print()
        cprint("📋 详细配置信息", 'CYAN', bold=True)
        print("-" * 60)
        print(f"   小说目录: {CONFIG['novel_dir']}")
        print(f"   数据目录: {DATA_DIR}")
        print(f"   模板目录: {os.path.join(BASE_DIR, 'templates')}")
        print(f"   静态目录: {os.path.join(BASE_DIR, 'static')}")
        print(f"\n   编辑器路径: {CONFIG['editor_path']}")
        print(f"   单实例端口: 49999")
        print(f"\n   阅读设置:")
        print(f"     默认主题: {CONFIG.get('theme', 'auto')}")
        print(f"     字体大小: {CONFIG.get('font_size', 16)}px")
        print(f"     行高: {CONFIG.get('line_height', 1.8)}")
        print(f"     每页字数: {CONFIG.get('words_per_page', 8000)}")
        print(f"     每页小说数: {CONFIG.get('per_page', 100)}")
        print(f"\n   标签设置:")
        print(f"     自动标签: {'✅' if CONFIG.get('auto_tag_enabled', True) else '❌'}")
        print(f"     派生标签: {'✅' if CONFIG.get('enable_derived_tags', True) else '❌'}")
        print(f"     关键词库: {len(TAG_KEYWORDS)} 个")
        print(f"     别名映射: {len(TAG_ALIASES)} 组")
        print(f"     派生规则: {len(TAG_IMPLICATIONS)} 条")
        print(f"\n   扫描设置:")
        print(f"     启动自动扫描: {'✅' if CONFIG.get('auto_scan_on_start', True) else '❌'}")
        print(f"     扫描间隔: {CONFIG.get('scan_interval_hours', 0)} 小时")
        print(f"     最大文件: {CONFIG.get('max_file_size_mb', 100)} MB")
        print(f"     扫描子目录: {'✅' if CONFIG.get('scan_subdirectories', False) else '❌'}")
        print("\n" + "-" * 60)
        
        if not is_reloader:
            threading.Thread(target=run_tray, daemon=True).start()
        
        cprint("🚀 启动 Flask 服务器...", 'GREEN', bold=True)
        debug_host = str(CONFIG.get('app_host', '127.0.0.1') or '127.0.0.1')
        if debug_host not in ('127.0.0.1', 'localhost', '::1'):
            print("⚠️ 调试模式存在安全风险，已强制绑定 127.0.0.1")
            debug_host = '127.0.0.1'
        logger.info(
            f"程序启动(调试模式) - 服务 {debug_host}:{CONFIG.get('app_port', 5000)}, "
            f"小说目录: {CONFIG.get('novel_dir')}"
        )
        app.run(debug=True, host=debug_host, port=int(CONFIG.get('app_port', 5000)))
        sys.exit(0)
    
    # 必须在任何自动扫描启动之前：判断上次扫描是否被中断
    check_interrupted_scan()

    # 清理上次进程遗留的全库检测锁（启动时不可能有扫描在跑，锁文件必为残留）
    try:
        _stale_lock = os.path.join(tempfile.gettempdir(), 'novel_manager_library_scan.lock')
        if os.path.exists(_stale_lock):
            os.remove(_stale_lock)
            print("🧹 已清理上次遗留的检测锁文件")
    except OSError:
        pass

    threading.Thread(target=run_tray, daemon=True).start()

    if not load_cache() and CONFIG.get('auto_scan_on_start', True):
        cprint("🔄 首次运行，开始后台扫描...", 'WARNING')
        thread = threading.Thread(target=scan_novel_files_background, args=(True,))
        thread.daemon = True
        thread.start()
    else:
        cprint(f"✅ 已加载 {len(novel_data)} 本小说缓存", 'GREEN')
        if CONFIG.get('auto_scan_on_start', True):
            cprint("🔍 后台检查文件更新...", 'BLUE')

        # ===== 启动时预加载最近阅读的书（可在配置页关闭或调整数量）=====
        # 桌面版内存充裕：开机后先把「你上次在读的书」的章节解析好，
        # 点进去就是现成的，不用等它读文件、切章节。
        preload_enabled = CONFIG.get('preload_recent_enabled', True)
        try:
            preload_count = int(CONFIG.get('preload_recent_count', 5) or 0)
        except (TypeError, ValueError):
            preload_count = 5
        preload_count = max(0, min(20, preload_count))

        def preload_recent():
            time.sleep(3)   # 让启动流程与后台扫描先跑起来，避免抢 IO
            try:
                records = load_reading_records()
                recent = sorted(
                    records.values(),
                    key=lambda r: r.get('timestamp', 0),
                    reverse=True
                )[:preload_count]
                loaded = 0
                for r in recent:
                    fp = r.get('file_path')
                    if not fp or not os.path.exists(fp) or fp in chapter_cache:
                        continue
                    parse_novel_details(fp)
                    loaded += 1
                if loaded:
                    print(f"⚡ 已预加载 {loaded} 本最近阅读书籍的章节")
            except Exception as e:
                print(f"⚠️ 预加载最近阅读失败：{e}")

        if preload_enabled and preload_count > 0:
            threading.Thread(target=preload_recent, daemon=True).start()
    
    def check_updates():
        time.sleep(2)
        if novel_data and CONFIG.get('auto_scan_on_start', True):
            scan_novel_files_background(full_scan=False)
    
    update_thread = threading.Thread(target=check_updates)
    update_thread.daemon = True
    update_thread.start()
    
    cprint("🚀 启动 Flask 服务器...", 'GREEN', bold=True)
    logger.info(
        f"程序启动 - 服务 {CONFIG.get('app_host', '127.0.0.1')}:{CONFIG.get('app_port', 5000)}, "
        f"小说目录: {CONFIG.get('novel_dir')}, 调试模式: {DEBUG_MODE}"
    )
    app.run(debug=False, 
            host=CONFIG.get('app_host', '127.0.0.1'), 
            port=CONFIG.get('app_port', 5000))
