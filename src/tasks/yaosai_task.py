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
    ok-script 的交互层只有 ``swipe(from, to, duration, settle_time)``，
    **没有** touch_down / touch_up。这里用"起点≈终点 + 超长 settle_time"
    等效于**在那个点上按住不动**：每次按住 ``WALK_HOLD`` 秒，
    松开后查一次 OCR，没看到提示就再按住一次。
"""

import re
import time

from src.tasks.combat_task import CombatTask

YAOSAI_MAIN = 'yaosai_main'
YAOSAI_WIN = 'yaosai_win'
YAOSAI_LOSE = 'yaosai_lose'
# 误点聊天框时出现的关闭按钮（这时 yaosai_main 仍然可见）
YAOSAI_TEXT_CLOSE = 'yaosai_text_close'
CHAT_CLOSE_WAIT = 1.0   # 点掉关闭按钮后等多久
NOT_IN_YAOSAI_MSG = '请在要塞里启动任务！'

# 向右走：直接在 rel(0.266, 0.762) **按住不放**
# （ok-script 没有 touch_down/touch_up，用"极短 drag + 超长 settle_time"
#   等效于按住这个点不动；settle 在 IPC / u2 上都有效）
WALK_FROM = (0.170, 0.762)      # 起点
WALK_TO = (0.266, 0.762)        # 终点（拖到这里后按住）
WALK_HOLD = 5.0            # 每次按住多少秒（用户指定 5 秒）
WALK_DURATION = 0.5             # 拖动本身多快（照抄忍道指引）
WALK_AFTER = 1.0           # 松手后等多久（和走动测试一致，已验证可用）
WALK_MAX = 40              # 最多按几次，防死循环
WALK_CHECK_TIMEOUT = 0.3   # 每次松开后查 OCR 的超时

# 「等待时间 / 预计时间」
WAIT_PATTERNS = (re.compile('等待时间'), re.compile('预计时间'))
WAIT_CHECK_TIMEOUT = 0.5
WAIT_MAX_ROUNDS = 120        # 最多等多久（轮）

# 战斗
BATTLE_MAX_LOOPS = 400
BATTLE_CHECK_EVERY = 2       # 每几轮查一次胜负模板
RESULT_POLL_MAX = 30         # 点屏幕中央最多几次（30 x 3 秒 = 90 秒）
RESULT_POLL_WAIT = 3.0       # 每次点击后等多久（用户指定 3 秒）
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

    def hold_at(self, rel, seconds):
        """在 rel 点**真正按住** seconds 秒，返回是否成功。

        优先用底层 ``interaction.click(x, y, down_time=seconds)`` ——
        这才是"按下 -> 保持 -> 抬起"；``swipe`` 的 settle_time 在部分通道上
        对"起点≈终点"的拖动不生效（人根本没走，却立刻被判定"没提示"）。
        """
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

    def close_chat_if_open(self):
        """如果误点了聊天框（显示 yaosai_text_close），点掉它。

        此时 yaosai_main 仍然可见，所以不能靠 in_yaosai() 判断。
        返回 True 表示确实点掉了聊天框。
        """
        try:
            box = self.find_one(YAOSAI_TEXT_CLOSE, threshold=0.8)
        except Exception as e:
            self.log_warning(f"查找 {YAOSAI_TEXT_CLOSE} 出错: {e}")
            return False
        if not box:
            return False
        self.log_info(f"检测到 {YAOSAI_TEXT_CLOSE}（误点了聊天框），点击关闭")
        self.click_box(box)
        self.sleep(CHAT_CLOSE_WAIT)
        return True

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
        self.log_info(f"向右走：在 rel{WALK_TO} 按住 {WALK_HOLD}s，"
                      f"松开后查一次「等待时间/预计时间」")
        for i in range(1, WALK_MAX + 1):
            if self.should_stop('自动要塞'):
                return False
            # 误点聊天框时先关掉，再继续往右走
            self.close_chat_if_open()
            t0 = time.time()
            if not self.hold_at(WALK_TO, WALK_HOLD):
                return False
            spent = time.time() - t0
            self.log_info(f"第 {i} 次按住结束，实际耗时 {spent:.1f}s")
            self.sleep(WALK_AFTER)
            if self._has_wait_text():
                self.log_info(f"第 {i} 次按住后看到「等待时间/预计时间」，停")
                return True
            # 没看到提示，说明还没走到；继续按住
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
                # 逃生判据：已经回到要塞主界面 = 战斗早就结束了，
                # 只是胜负模板没认出来。再点下去就变成"在主页面乱点"。
                if self.in_yaosai():
                    self.log_warning(f"第 {i} 轮：已经在要塞主界面了，"
                                     f"判定这一场结束（没认到胜负模板）")
                    return None

            # 前 10 轮把点击打出来：要确认"到底点了没有、点在哪"。
            # 后面关了，免得刷屏。
            verbose = i <= 10
            # 节奏对齐丰饶之间的 battle_loop（那套实测能正常出招）:
            #   普攻 x2 -> 一技能 -> 二技能 -> 等 0.12 -> 大招 -> 等 0.3
            # 要塞额外多 替身 / 密卷 / 通灵。
            # ⚠️ normal_attack / skill_1 / ... 这些包装方法**没有 log 参数**，
            #    直接传 log= 会 TypeError（2026-12-12 就这么崩过）。
            #    要日志就调底层 click_button(name, after_sleep, log=)。
            self.click_button('普攻', 0.08, log=verbose)
            self.click_button('普攻', 0.12, log=verbose)
            self.click_button('一技能', log=verbose)
            self.click_button('二技能', log=verbose)
            self.sleep(0.12)
            self.click_button('大招', log=verbose)
            self.click_button('替身', log=verbose)
            self.click_button('密卷', log=verbose)
            self.click_button('通灵', log=verbose)
            self.sleep(0.30)

        self.log_warning(f"打了 {BATTLE_MAX_LOOPS} 轮都没出胜负")
        return None

    def click_center_until_gone(self):
        """持续点屏幕中央，直到胜负模板消失 / 回到要塞。"""
        self.log_info("点屏幕中央收掉结算")
        for i in range(1, RESULT_POLL_MAX + 1):
            if self.should_stop('自动要塞'):
                return False
            if not self._has_result():
                self.log_info(f"第 {i} 次检查：胜负模板已消失")
                return True
            # 已经回到要塞主界面 = 结算早就收掉了
            if self.in_yaosai():
                self.log_info(f"第 {i} 次检查：已经回到要塞主界面，结算结束")
                return True
            self.log_info(f"第 {i}/{RESULT_POLL_MAX} 次点屏幕中央收结算")
            self.click_relative(0.5, 0.5)
            self.sleep(RESULT_POLL_WAIT)
        self.log_warning(f"点了 {RESULT_POLL_MAX} 次仍然有胜负模板 / 不在要塞")
        return False
