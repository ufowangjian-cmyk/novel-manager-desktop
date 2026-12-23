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
