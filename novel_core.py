"""两版共享的纯逻辑：桌面版 novel-manager.py 与 Docker 版 novel_manager.py 都 import 这里。

改之前先看清四条规矩：

1. 只依赖标准库 —— 不许 import flask / pystray / psutil / 任何框架或平台相关的包；
2. 只放纯函数与常量 —— 不读配置、不碰 data/、不写文件、不起线程；
3. 这里改一次等于两版同时改：改完必须在两版各跑一次同一批 TXT 的输出比对，
   不能「看着对」就收工；
4. 部署层与平台差异（Windows 托盘、EmEditor 联动、多用户登录、SQLite 存储层）
   属于各自主程序，不要往这里塞。

两版文件的位置不同（桌面诡异项目根目录、Docker 挂载在 /app），但内容必须逐字一致；
任何一边改了这里，另一边也要同步同一份。
"""

import hashlib
import logging
import os
import re

logger = logging.getLogger('novel_core')


# ==================== 作品指纹（work_id）====================
# work_id 是「这本书」的稳定标识，与文件名无关，因此改文件名不会丢阅读记录。
#
# 算法：MinHash 风格的「最小行哈希集合」
#   1. 把正文按行归一化（去掉所有空白符），过滤掉过短的行（空行/纯序号）
#   2. 给每一行算一个固定的随机优先级（种子固定 → 跨进程/重启稳定）
#   3. 取优先级最小的 K 行，作为这本书的「指纹集合」
#   4. work_id = 指纹集合排序后整体哈希
#
# 为什么不用「全文 sha256」或「均匀抽样」：
#   * 全文哈希：改一个字就全变，记录会断
#   * 均匀抽样：按位置抽样，只要「追加/插入」都会整体错位，记录也会断
#   * 最小行哈希集合：对追加、插入、删除、局部修改都稳定，
#     只有大面积替换正文才会明显下降，这时用相似度兜底
#
# 匹配策略：
#   1. work_id 完全相等          → 同一本书（改名/改少量内容）
#   2. 指纹集合相似度 >= 阈值     → 同一本书（内容被大改）
#   3. 扫描缓存里的 work_id       → 兜底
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

    max_bytes 为 None 时读全文（建库用）；否则只读指定字节数（阅读页快路径）。
    读不到/解码失败返回空串，不抛异常 —— 调用方按「无正文」处理。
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


# ==================== 章节标题与文本行判定 ====================
# 两版共用同一份：改这里等于两版同时改。


_BARE_CHAPTER_WORDS = (
    '楔子', '引子', '引言', '前言', '前传', '外传', '后传',
    '序言', '正文', '番外', '间幕', '后记', '尾声',
)


_BARE_CHAPTER_ALT = '|'.join(_BARE_CHAPTER_WORDS)


LEVEL1_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[册集卷部]|[上下前后中终序][册集卷部])\s*[：:\s·]?\s*.*$')


LEVEL2_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[篇章]|[上下前后中终序][篇章]|' + _BARE_CHAPTER_ALT + r')\s*[：:\s·]?\s*.*$')


LEVEL3_PATTERN = re.compile(r'^\s*(?:第(?:\d+|[〇零一二三四五六七八九十百千万]+)[节回目幕])\s*[：:\s·]?\s*.{1,30}$')


BARE_LEVEL3_PATTERN = re.compile(r'^\s*第(?:\d+|[〇零一二三四五六七八九十百千万]+)[节回目幕]\s*[：:]?\s*$')


def is_level3(line_clean):
    return bool(LEVEL3_PATTERN.match(line_clean) or BARE_LEVEL3_PATTERN.match(line_clean))


# 一行里粘连了两级及以上章节标记（「第一部：上海篇第二篇：师侄」这种）：
# 它按 LEVEL1 命中后，到下一个章节标题之间往往只剩空行，mark_empty_chapters
# 会把整行判成「只有标题没有正文」。但它其实是卷 + 篇挤在一行，不是纯分隔标题，
# 标空会让目录里出现点不进去的死条目，还顶着「空」徽标。
#
# 只认「第N+量词」这种强标记，不认裸的「上篇 / 后记 / 后传」：
# 后者太容易撞上正常副标题（「第一卷：太后篇」里就含「后篇」二字），
# 而真正挤在一行的复合标题几乎都是「第X部：…第Y篇：…」形态。
_MULTI_LEVEL_HEAD_RE = re.compile(
    r'第(?:\d+|[〇零一二三四五六七八九十百千万]+)[册集卷部篇章回节目]'
)


def is_multi_level_title(title):
    """标题里出现两个及以上「第N章/篇/节/部」标记 → 多级标题挤在同一行"""
    return len(_MULTI_LEVEL_HEAD_RE.findall(title or '')) >= 2


def relax_multi_level_empty(chapters):
    """把「多级标题挤一行」而被误标成 is_empty 的章节改回 False（幂等）。

    判定规则升级前写进缓存 / SQLite 章节索引的 is_empty 不会自己重算；
    读出来时过一遍这里即可立刻纠正，不必清缓存、也不必整库重扫。
    """
    for ch in chapters or []:
        if ch.get('is_empty') and is_multi_level_title(ch.get('text')):
            ch['is_empty'] = False
    return chapters


# 阅读页「这一页有没有正文」判定：排除章节标题行与纯符号分隔行，
# 整页都是标题/分隔符时前端显示占位图，而不是一篇空白。
#
# ⚠️ 这套判据**故意比 LEVEL1/2/3_PATTERN 宽松**，是原有行为的等价搬迁，不要为了「去重」合并：
#   1) 标题判定用「以『第』开头 且 含 章/卷/篇/节/回/部/集」，而 LEVEL*_PATTERN 是严格正则，
#      所以「楔子」「正文」「第3节 出发」在这里算正文，在正则里算标题；
#   2) 分隔符只剔除符号、不剔除数字，纯数字行（页码残留）算正文，而 is_separator_line 把数字也算分隔符。
#   两处差异会让约两成页面的结论相反，合并后大量正常页面会误显示「无正文」占位图。
_PAGE_SEPARATOR_CHARS = ('*', '＊', '—', '－', '–', '─', '━', '▬', '■', '□', '≡', '█',
                         '~', '～', '…', '·', '•', '。', '．', '・', '#', '/', '|', '+',
                         '❖', '✧', '⋆', '✽', '❋', '⁂', '◆')
_PAGE_TITLE_KEYWORDS = ('章', '卷', '篇', '节', '回', '部', '集')


def page_has_content(lines):
    """本页是否存在「真正的正文」（排除章节标题行与纯符号分隔行）

    Args:
        lines: 当前页的行列表（content_lines）

    Returns:
        bool: True 表示有正文，False 表示整页都是标题/分隔符/空行
    """
    if not lines:
        return False

    for line in lines:
        trimmed = (line or '').strip()
        if not trimmed:
            continue

        # 章节标题行：以「第」开头且含章节关键字
        if trimmed.startswith('第') and any(k in trimmed for k in _PAGE_TITLE_KEYWORDS):
            continue

        # 纯符号分隔行：10 字以内且剔除符号后为空
        if len(trimmed) <= 10:
            chars = trimmed
            for ch in _PAGE_SEPARATOR_CHARS:
                chars = chars.replace(ch, '')
            if not chars:
                continue

        # 只要有一行既不是标题也不是分隔符，就算有正文
        return True

    return False


def _clean_line(s):
    """去掉首尾空白及零宽字符（简介/预览/元数据判定统一入口）"""
    return s.strip(' \t\r\n\u3000\u200b\ufeff')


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


_IMG_MARK_RE = re.compile(r'\[\s*img\s*[:：]?[^\]]*\]', re.IGNORECASE)


_SEPARATOR_RE = re.compile(
    r'^[\d\s\-/\\\.=_*#~·•。・．—–─━▬■□≡█○●◎＊※◇♦♢★☆❖✧⋆✽❋⁂﹡◆♡♥✿❀🌸🌺🌻💐☀☁☂☃♪♫♩♬→←↑↓↔⇒+＋＝－＿＃｜／＼|]{2,}$'
)


_PURE_DATE_RE = re.compile(r'^\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日]?$')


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


_BARE_CH_TITLES = _BARE_CHAPTER_WORDS


_SENTENCE_PUNCT_RE = re.compile(r'[，。！？；、,\.!\?;]')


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


# ==================== 简介与预览提取 ====================
# 两版共用同一份：改这里等于两版同时改。


_INTRO_MARKERS = (
    '简介', '内容简介', '作品简介', '故事简介', '小说简介',
    '写在前面', '文案', '介绍', '故事介绍', '题记',
    '作者言', '作者语', '作者的话', '自序', '作者注', '作者按', '说明',
    '书籍简介', '本书简介', '文章简介',
)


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


# ==================== 文本读取与命名 ====================
# 四个两版必须同款的工具：去扩展名、名称归一、读文件头、整本读取解码。
#
# 为什么值得共用：读文件头的解码顺序两版曾经不同 —— Docker 版先按 text 模式
# 试 utf-8，失败后退到 utf-8/errors='ignore'，于是 GBK 书头直接丢字，书名作者
# 站点全解析不出来；整本读取的返回值也一边二元组、一边三元组，调用点各自适配，
# 改一处得记两套。现在统一到这份实现。
#
# chardet 不是标准库：两版都把它当硬依赖（见 requirements.txt），这里仍按可选
# 导入处理 —— 缺失时退回 utf-8，避免核心模块在精简环境里 import 就炸。

try:
    import chardet
except ImportError:  # pragma: no cover - 两版正常环境都装了
    chardet = None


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


def normalize_name(name, type='site'):
    """标准化名称：站点去空白转小写，作者/标签转小写，「未知」原样返回。"""
    if not name or name == '未知作者' or name == '未知网站' or name == '未知':
        return name

    if type == 'site':
        return name.strip().lower()
    if type == 'author':
        return name.lower()
    if type == 'tag':
        return name.lower()
    return name.strip()


def read_file_header(file_path, max_size=16384):
    """只读文件头部若干字节并解码。

    解码顺序 utf-8 → gbk → utf-8(errors='ignore')：GBK 书头必须先试 gbk，
    落到 errors='ignore' 就等于把中文全删掉。读不到返回 None。
    """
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

    detected = 'utf-8'
    if chardet is not None:
        try:
            detected = chardet.detect(raw_data[:65536]).get('encoding') or 'utf-8'
        except Exception:
            detected = 'utf-8'
    return raw_data, raw_data.decode(detected, errors='ignore'), detected


# ==================== 文件指纹（缓存失效判定）====================
def get_file_hash(file_path):
    """文件快速指纹：字节数 + 纳秒级 mtime。

    只用来判断「文件变没变」，不做内容哈希 —— 一次扫描几千本，
    这个函数每本都要调一次，开销必须接近 0。

    为什么必须是纳秒：同一秒内改两次文件（保存后立刻再存一次）用秒级
    mtime 判断不出来，缓存会一直留旧内容。反过来，格式一变整库缓存全部
    失配（每本都会重新解析一遍），所以两版必须用同一写法，不能一边秒、
    一边纳秒。

    失败返回 None，由调用方决定是记日志还是当作「已变化」。
    """
    try:
        st = os.stat(file_path)
    except OSError:
        return None
    mtime_ns = getattr(st, 'st_mtime_ns', None)
    if mtime_ns is None:
        mtime_ns = int(st.st_mtime * 1_000_000_000)
    return f"{st.st_size}_{mtime_ns}"


# ==================== 标签：规则派生 + 打分 ====================
# 媒体标签：只由配图目录里的实际文件类型决定，绝不参与正文关键词匹配。
MEDIA_TAG_NAMES = frozenset({'配图', '视频', '音频'})

# 这一层只管「怎么算」，不管「规则从哪来」：
#   关键词表、别名表、派生规则、基准密度表都由调用方读好 JSON 再传进来，
#   核心不读 data/、不碰文件，也不持有可变全局状态（两版的规则热重载各自负责写盘）。
#
# 两版原来的差别都在这儿收敛掉：
#   * 别名归一：Docker 版每次 O(规则数) 逐条比对，桌面版用预建查找表 → 统一用查找表
#   * 派生标签：Docker 版不看 enable_derived_tags，桌面版看 → 统一由调用方判定后调用
#   * 关键词大小写：只有 Docker 版把纯英文关键词转小写 → 统一转（否则大写关键词永远命中不到）

TAG_WEIGHT_FILENAME = 6
TAG_WEIGHT_CHAPTER = 4
TAG_WEIGHT_INTRO = 2
TAG_WEIGHT_BODY = 1
TAG_DERIVED_FACTOR = 0.5

# 正文命中门槛：密度需达到该词基准密度的倍数
TAG_DENSITY_FACTOR = 1.5
# 正文命中门槛：绝对下限（次/万字），防止基准极低的词一次命中就打标
TAG_MIN_PER_10K = 1.5
# 正文命中门槛：最少出现次数
TAG_MIN_COUNT = 2

# 否定上下文：「不是出轨」「没有出轨」不算命中。
# 只认紧挨着关键词的否定，单字「不」刻意不收 ——「不同性格」里的「同性」会被误杀。
_TAG_NEG_PHRASES = ('不是', '没有', '并非', '不算', '不含', '不涉', '绝不是',
                    '杜绝', '拒绝', '无任何', '没有任何')
_TAG_NEG_CHARS = '没非未无别'


def normalize_tag_keywords(keywords):
    """英文关键词统一小写，避免重载后大小写不一致导致命中不到。"""
    if not isinstance(keywords, list):
        return []
    return [k.lower() if isinstance(k, str) and k.isalpha() else k
            for k in keywords if k]


def build_keyword_lower(keywords):
    """关键词的小写副本，与关键词表一一对应（打标时按下标取原词）。"""
    return [str(k).lower() for k in (keywords or [])]


def build_alias_lookup(aliases):
    """{别名小写: 主标签} 查找表，别名归一不必每次遍历规则。"""
    lookup = {}
    for main_tag, alias_list in (aliases or {}).items():
        main = str(main_tag)
        lookup[main.lower()] = main
        for alias in (alias_list or []):
            alias_text = str(alias).strip()
            if alias_text:
                lookup[alias_text.lower()] = main
    return lookup


def normalize_tag(tag, alias_to_main):
    """把各种别名统一为主标签。"""
    if not tag:
        return ''
    tag = str(tag).lower().strip()
    return alias_to_main.get(tag, tag)


def clean_tags(tags_list, alias_to_main):
    """清理和规范化标签：别名归一、去重、丢掉「无」和过长垃圾。"""
    if not tags_list:
        return []

    mapped = [normalize_tag(tag, alias_to_main) for tag in tags_list if tag]

    seen = set()
    result = []
    for tag in mapped:
        tag = tag.strip()
        if tag and tag != '无' and len(tag) <= 12:
            if tag not in seen:
                seen.add(tag)
                result.append(tag)

    return result


def derive_tags(original_tags_list, implications):
    """根据已有标签推导隐含的上级标签（多轮传递，直到不再新增）。"""
    if not original_tags_list:
        return []

    result = set(original_tags_list)
    queue = list(result)
    while queue:
        tag = queue.pop()
        for implied_tag in (implications or {}).get(tag, []):
            if implied_tag not in result:
                result.add(implied_tag)
                queue.append(implied_tag)

    return list(result)


def _tag_body_gate(keyword_lower, base_density,
                   min_count=TAG_MIN_COUNT, min_per_10k=TAG_MIN_PER_10K,
                   factor=TAG_DENSITY_FACTOR):
    """正文打标门槛：(最少次数, 最低密度次/万字)。

    base_density 是「该词在全书库的基准密度」表；表里没有这个词（新加的关键词）
    就用保守的默认值，避免一两次偶然命中就打标。
    """
    base = (base_density or {}).get(keyword_lower)
    if base:
        return min_count, max(min_per_10k, base * factor)
    return min_count + 1, min_per_10k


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


def score_tags(tags, sources):
    """给标签排序：置顶层（状态 / 显式声明）在前，其余按信号权重降序。

    sources: {'meta','status','derived','filename','chapter','intro','body'}
    结果可复现：同分按标签名升序，不受 set 遍历顺序影响。
    """
    if not tags:
        return []

    meta_tags = sources.get('meta') or set()
    status_tags = sources.get('status') or set()
    derived_tags = sources.get('derived') or set()
    filename_text = sources.get('filename') or ''
    chapter_text = sources.get('chapter') or ''
    intro_text = sources.get('intro') or ''
    body_text = sources.get('body') or ''

    pinned = []     # (固定顺序, 标签) —— 状态 / 显式声明
    scored = []     # (权重, 标签)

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
        # 次数封顶，避免超长文本里高频词把权重撑爆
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
