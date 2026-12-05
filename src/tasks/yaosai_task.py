"""自动要塞。

流程（用户指定）：
    1. 先看有没有 ``yaosai_main``；没有 -> 直接结束，提示
       「请在要塞里启动任务！」
    2. 有 -> 向右走：按住 ``rel(0.170, 0.762)`` 拖到 ``rel(0.266, 0.762)``，
       直到 OCR 认到「等待时间」或「预计时间」才停
    3. 继续 OCR 盯这两个词，**它们消失**就判定进入战斗
    4. 战斗：持续点 普攻 / 技能 / 大招 / 替身 / 密卷 / 通灵，
       直到出现 ``yaosai_win`` 或 ``yaosai_lose``
    5. 持续点屏幕中央，直到它们消失
    6. 再查 ``yaosai_main``：没有 -> 结束并提示；有 -> 回到第 2 步

关于"按住不放"：
    ok-script 的交互层只有 ``swipe(from, to, duration, settle_time)`` 和
    ``click``，**没有** touch_down / touch_up 原语，所以做不到"一直按着不松"。
    这里用**连续短拖动**模拟：每次拖 1.2 秒，拖完立刻查一次 OCR，
    没到位就再拖一次。效果是人物持续向右走、我们边走边看提示。
    想更接近"按住不放"就把 ``WALK_DURATION`` 调大（代价是发现提示更晚）。
"""

import re

from src.tasks.combat_task import CombatTask

YAOSAI_MAIN = 'yaosai_main'
YAOSAI_WIN = 'yaosai_win'
YAOSAI_LOSE = 'yaosai_lose'
NOT_IN_YAOSAI_MSG = '请在要塞里启动任务！'

# 向右走（做法参考 guide_nav.gesture：靠 settle_time 保持"按住"）
WALK_FROM = (0.170, 0.762)
WALK_TO = (0.266, 0.762)
WALK_DURATION = 0.5          # 拖动本身多快（IPC 上被忽略，纯 ADB 上生效）
WALK_SETTLE = 5.0            # ★ 拖到右边后**继续按住 5 秒** = 人物持续向右走（用户指定）
WALK_AFTER = 0.3             # 松手后等多久再去查 OCR
WALK_MAX = 40                # 最多拖几次，防死循环
WALK_CHECK_TIMEOUT = 0.3     # 每次松手后查 OCR 的超时

# 「等待时间 / 预计时间」
WAIT_PATTERNS = (re.compile('等待时间'), re.compile('预计时间'))
WAIT_CHECK_TIMEOUT = 0.5
WAIT_MAX_ROUNDS = 120        # 最多等多久（轮）

# 战斗
BATTLE_MAX_LOOPS = 400
BATTLE_CHECK_EVERY = 2       # 每几轮查一次胜负模板
RESULT_POLL_MAX = 90         # 点屏幕中央最多几次
ROUND_MAX = 30               # 最多打几场


class YaoSaiTask(CombatTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "自动要塞"
        self.description = "自动在要塞里移动、进战斗、打完继续"

    # ---------------- 主流程 ----------------

    def run(self):
        self.log_info("开始自动要塞...")

        if not self.in_yaosai():
            self.log_error(NOT_IN_YAOSAI_MSG)
            return

        for round_no in range(1, ROUND_MAX + 1):
            if self.should_stop('自动要塞'):
                return
            self.log_info(f"===== 第 {round_no} 场 =====")

            # 1. 向右走，直到看到「等待时间」/「预计时间」
            if not self.walk_until_waiting():
                self.log_warning("走了一段也没看到「等待时间」/「预计时间」")
                if not self.in_yaosai():
                    self.log_error(NOT_IN_YAOSAI_MSG)
                return

            # 2. 等这两个词消失 = 进入战斗
            if not self.wait_until_started():
                self.log_warning("等不到开战（提示一直不消失），结束")
                return

            # 3. 打
            self.battle_until_result()

            # 4. 点屏幕中央收掉结算
            self.click_center_until_gone()

            # 5. 回到要塞里就继续下一场
            self.sleep(1.0)
            if not self.in_yaosai():
                self.log_error(NOT_IN_YAOSAI_MSG)
                return
            self.log_info(f"第 {round_no} 场结束，还在要塞里，继续")

        self.log_warning(f"达到上限 {ROUND_MAX} 场，结束")
        self.log_info("自动要塞任务结束")

    # ---------------- 判定 ----------------

    def in_yaosai(self):
        """当前是否在要塞主界面。"""
        try:
            return self.find_one(YAOSAI_MAIN, threshold=0.8) is not None
        except Exception as e:
            self.log_warning(f"查找 {YAOSAI_MAIN} 出错: {e}")
            return False

    def _has_wait_text(self, time_out=WALK_CHECK_TIMEOUT):
        """画面上有没有「等待时间」或「预计时间」。"""
        try:
            boxes = self.wait_ocr(match=list(WAIT_PATTERNS), time_out=time_out)
            return bool(boxes)
        except Exception as e:
            self.log_warning(f"OCR 查等待时间出错: {e}")
            return False

    def _has_result(self):
        """画面上有没有 yaosai_win / yaosai_lose。"""
        try:
            if self.find_one(YAOSAI_WIN, threshold=0.8):
                return YAOSAI_WIN
            if self.find_one(YAOSAI_LOSE, threshold=0.8):
                return YAOSAI_LOSE
        except Exception as e:
            self.log_warning(f"查找胜负模板出错: {e}")
        return None

    # ---------------- 移动 ----------------

    def walk_until_waiting(self):
        """向右走，直到出现「等待时间」/「预计时间」。"""
        self.log_info(f"向右走：{WALK_FROM} -> {WALK_TO}，"
                      f"拖到位后按住 {WALK_SETTLE}s（人物持续走）")
        for i in range(1, WALK_MAX + 1):
            if self.should_stop('自动要塞'):
                return False
            try:
                # 和 guide_nav.gesture 一样的传参方式：
                #   duration = 拖动多快（IPC 忽略）
                #   settle   = 拖到终点后继续按住多久（IPC/u2 有效）← 5 秒在这里
                self.swipe(*WALK_FROM, *WALK_TO,
                           duration=WALK_DURATION, settle_time=WALK_SETTLE,
                           after_sleep=WALK_AFTER)
            except Exception as e:
                self.log_warning(f"第 {i} 次拖动出错: {e}")
                return False
            if self._has_wait_text():
                self.log_info(f"第 {i} 次拖动后看到「等待时间/预计时间」，停")
                return True
        return False

    def wait_until_started(self):
        """等「等待时间/预计时间」消失，即进入战斗。"""
        self.log_info("已看到等待提示，等它消失（= 进战斗）")
        for i in range(1, WAIT_MAX_ROUNDS + 1):
            if self.should_stop('自动要塞'):
                return False
            if not self._has_wait_text(WAIT_CHECK_TIMEOUT):
                self.log_info(f"第 {i} 轮：等待提示已消失，判定进入战斗")
                return True
            self.sleep(0.5)
        return False

    # ---------------- 战斗 ----------------

    def battle_until_result(self):
        """持续点技能，直到出现 yaosai_win / yaosai_lose。"""
        self.log_info("开始点技能，直到出胜负")
        if not self.ensure_combat_layout(max_frames=12, log=True):
            self.log_warning("没识别出战斗布局，仍然按固定按钮尝试（要塞 HUD 可能不同）")

        for i in range(1, BATTLE_MAX_LOOPS + 1):
            if self.should_stop('自动要塞'):
                return None
            if i % BATTLE_CHECK_EVERY == 0:
                result = self._has_result()
                if result:
                    self.log_info(f"第 {i} 轮检测到 {result}，这一场结束")
                    return result

            self.normal_attack(after_sleep=0.08)
            self.normal_attack(after_sleep=0.10)
            self.skill_1()
            self.skill_2()
            self.sleep(0.10)
            self.ultimate()
            self.skill_1()
            self.sleep(0.10)
            self.substitution()
            self.secret_scroll()
            self.summon()
            self.sleep(0.20)

        self.log_warning(f"打了 {BATTLE_MAX_LOOPS} 轮都没出胜负")
        return None

    def click_center_until_gone(self):
        """持续点屏幕中央，直到胜负模板消失。"""
        self.log_info("点屏幕中央收掉结算")
        for i in range(1, RESULT_POLL_MAX + 1):
            if self.should_stop('自动要塞'):
                return False
            if not self._has_result():
                self.log_info(f"第 {i} 次点击后胜负模板已消失")
                return True
            self.click_relative(0.5, 0.5)
            self.sleep(1.0)
        self.log_warning(f"点了 {RESULT_POLL_MAX} 次仍然有胜负模板")
        return False
