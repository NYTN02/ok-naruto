"""调试任务：要塞走动测试。

只做一件事：在 ``rel(0.266, 0.762)`` 按住 N 秒，看人物有没有往右走、
以及 OCR 能不能认到「等待时间」/「预计时间」。
用来单独排查"按住没生效 / 人没走 / 提示认不到"，不必跑整套自动要塞。
**不要求当前在要塞里**，在任意界面跑都能测按住与走动。
"""

import re
import time

from src.tasks.page_nav import PageNavTask

YAOSAI_MAIN = 'yaosai_main'
NOT_IN_YAOSAI_MSG = '请在要塞里启动任务！'

# 「等待时间 / 预计时间」（子串匹配）
WAIT_PATTERNS = (re.compile('等待时间'), re.compile('预计时间'))
WAIT_CHECK_TIMEOUT = 0.5

# 默认按住的点（和正式任务一致）
WALK_FROM = (0.170, 0.762)      # 起点（和正式任务一致）
WALK_TO = (0.266, 0.762)        # 终点（也是按住的点）
WALK_DURATION = 0.5             # 拖动本身多快（照抄忍道指引）
WALK_AFTER = 1.0                # 松手后等多久（照抄忍道指引）
DEFAULT_HOLD_REL = WALK_TO
HOLD_AFTER = 0.3


class DebugYaosaiWalkTask(PageNavTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "要塞走动测试"
        self.description = "调试用：验证在要塞里按住某点能否让人物走动"

        self.default_config['按住秒数'] = 5
        self.config_type['按住秒数'] = {'default': 5}
        self.config_description['按住秒数'] = (
            '每次按住多少秒。想验证"按住是否真的持续"就设 5，'
            '日志会打印实际耗时 —— 明显小于设定值说明按住没生效。')

        self.default_config['按住几次'] = 3
        self.config_type['按住几次'] = {'default': 3}
        self.config_description['按住几次'] = '连续按住几次（每次之间会查一次 OCR）'

    # ---------------- 按住 ----------------

    def hold_at(self, rel, seconds):
        """在 rel 点真正按住 seconds 秒，返回是否成功。"""
        x = int(self.width * rel[0])
        y = int(self.height * rel[1])

        # 照抄 guide_nav.gesture 的做法：真拖一段距离 + settle 在终点按住。
        # ⚠️ 不能用"起点终点差 1 像素"：那会被当成**点击**，不会保持按住
        #    （实测"完全没反应"，人物连抖都不抖）。
        x1 = int(self.width * WALK_FROM[0])
        y1 = int(self.height * WALK_FROM[1])
        x2 = int(self.width * WALK_TO[0])
        y2 = int(self.height * WALK_TO[1])
        duration = WALK_DURATION
        settle = seconds
        self.log_info(f"[手势] 按住拖动 ({x1},{y1}) -> ({x2},{y2}) "
                      f"duration={duration}s settle={settle}s "
                      f"之后等 {WALK_AFTER}s")
        self.swipe(x1, y1, x2, y2, duration=duration,
                   settle_time=settle, after_sleep=WALK_AFTER)
        return True

    def has_wait_text(self):
        try:
            boxes = self.wait_ocr(match=list(WAIT_PATTERNS),
                                  time_out=WAIT_CHECK_TIMEOUT)
            texts = []
            for b in (boxes or []):
                texts.append(str(getattr(b, 'name', b))[:20])
            if boxes:
                self.log_info(f"OCR 看到等待提示: {texts}")
                return True
            self.log_info("OCR 没看到「等待时间/预计时间」")
            return False
        except Exception as e:
            self.log_warning(f"OCR 出错: {e}")
            return False

    # ---------------- 主流程 ----------------

    def run(self):
        self.log_info("开始要塞走动测试（不检查是否在要塞里）")

        try:
            seconds = int(self.config.get('按住秒数', 5))
        except Exception:
            seconds = 5
        try:
            rounds = int(self.config.get('按住几次', 3))
        except Exception:
            rounds = 3
        seconds = max(1, min(30, seconds))
        rounds = max(1, min(20, rounds))

        rel = DEFAULT_HOLD_REL
        x = int(self.width * rel[0])
        y = int(self.height * rel[1])
        self.log_info(f"按住点 rel{rel} = 像素 ({x}, {y})；"
                      f"每次 {seconds}s，共 {rounds} 次")

        for i in range(1, rounds + 1):
            if self.should_stop('要塞走动测试'):
                return
            self.log_info(f"===== 第 {i}/{rounds} 次按住开始 =====")
            t0 = time.time()
            ok = self.hold_at(WALK_TO, seconds)
            spent = time.time() - t0
            self.log_info(f"第 {i} 次按住结束：成功={ok} 实际耗时 {spent:.2f}s"
                          + ("（≈设定值 ✓）" if spent >= seconds * 0.8
                             else "（明显短于设定值 ✗ 按住没生效）"))
            self.sleep(HOLD_AFTER)
            self.has_wait_text()

        self.log_info("要塞走动测试结束")
