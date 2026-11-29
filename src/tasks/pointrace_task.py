from src.tasks.guide_nav import GuideNavTask
import re

# 进入方式：走「指南」列表（原来是在主页面找 main_pointrace，
# 每个玩家主页背景不同，经常匹配不到）
GUIDE_ITEM = 'guide_pointrace'
GUIDE_TEXT = '积分赛'   # 指南列表里条目的文字（OCR 识别）
REWARD_ITEM_TEXT = '积分赛'   # 走「奖励」时在每日任务里识别的文字
GUIDE_GO = 'guide_pointracego'

# 挑战没成功时额外重试的次数（1 表示最多打两次）
CHALLENGE_RETRY = 1

# 战斗失败时会弹出「试试以下变强途径吧」，点击它之后才会回到挑战界面。
# 关键词就是这句原文（子串匹配）。
LOSE_KEYWORD = '试试以下变强途径吧'
LOSE_WAIT = 1.0        # 点掉之后的等待（用户指定 1 秒）
LOSE_MAX_CLICKS = 10  # 最多点几次，防止一直匹配到同一处死循环
# 「试试以下变强途径吧」那个界面上要点的位置（用户实测：点文字本身不管用）
# 点掉「确定」之后，等「试试以下变强途径吧」淡入最多几轮（每轮 1 秒）
LOSE_APPEAR_LOOPS = 4
LOSE_CLICK_REL = (0.917, 0.100)

# 「进入积分赛并展开对手列表」失败（没检测到并点到 pointrace_challenge）时，
# 回主页面重新进入的额外重试次数。用户要求只重试一次。
ENTRY_RETRY = 1

# 本队战力：先在画面里找 pointrace_personalpower 图标，再 OCR 它右侧的数字。
# 原来靠全屏 OCR 找「本队战力」这几个字，那个词受字体和背景影响、识别不稳；
# 图标是固定图，模板匹配很稳，数值又固定在图标右侧同一行。
POWER_FEATURE = 'pointrace_personalpower'
POWER_RETRY = 3                  # 最多尝试几轮
POWER_REGION_WIDTH_RATIO = 2.5   # 向右扫的宽度 = 图标宽 × 这个倍数
# 垂直方向要收紧：放宽太多会把上下行的数字也框进来。
# 取 0.3 => 区域高 = 图标高 × 1.6，刚好裹住同一行。
POWER_REGION_PAD_RATIO = 0.3


class PointRaceTask(GuideNavTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "积分赛"
        self.description = "自动领取积分赛奖励并进行挑战"  # 可选
        self.add_entry_mode_config(REWARD_ITEM_TEXT)


    def run(self):
        self.log_info("开始积分赛...")

        # ========== 1. 进入积分赛并展开对手列表（失败重试一次）==========
        # 用户要求：如果没检测到并点到「挑战」(pointrace_challenge)，
        # 就回主页面重新进来再试，只重试一次。
        entered = False
        for attempt in range(ENTRY_RETRY + 1):
            if attempt:
                self.log_warning(f"===== 重新进入积分赛（第 {attempt} 次重试）=====")

            if not self.enter_by_mode(GUIDE_TEXT, GUIDE_GO,
                                          reward_item_text=REWARD_ITEM_TEXT,
                                          item_feature=GUIDE_ITEM):
                self.log_warning("没能通过指南进入积分赛")
            else:
                self.sleep(1.2)
                # 点击屏幕中央五次，点掉进入后可能出现的提示
                for i in range(5):
                    self.click_relative(0.5, 0.5)
                    self.sleep(0.8)

                # 这一步内部会检测并点击 pointrace_challenge
                if self.ensure_opponent_screen():
                    entered = True
                    break
                self.log_warning("没有检测到并点到「挑战」，准备重试")

            if attempt < ENTRY_RETRY:
                self.log_warning(f"回主页面重新进入积分赛（{attempt + 1}/{ENTRY_RETRY}）")
                self.back_to_main(max_rounds=12, interval=0.8, log=False)
                self.sleep(1.0)

        if not entered:
            self.log_error(f"重试 {ENTRY_RETRY} 次仍没能进入积分赛挑战界面，任务终止")
            self.back_to_main(max_rounds=12, interval=0.8, log=False)
            return

        # ========== 2. 循环挑战 ==========
        max_loops = 20
        exit_reason = "正常结束"

        for loop in range(max_loops):
            if self.should_stop('积分赛挑战'):
                exit_reason = "已被停止"
                break
            self.log_info(f"--- 第 {loop + 1} 轮 ---")

            # 2.1 检查挑战次数（在中间页面检测）
            if self.check_challenge_count_zero():
                exit_reason = "挑战次数为 0"
                self.log_info(exit_reason)
                break

            # 2.2 确保处在「选对手」界面
            #     一场打完游戏会退回 pointrace_challenge 那个界面，
            #     必须再点一次它才会展开对手列表（pointrace_personalpower 才出现）
            if not self.ensure_opponent_screen():
                exit_reason = "没能进入选对手界面"
                self.log_error(exit_reason)
                break

            # 2.3 识别本队战力
            my_power = self.get_my_power()
            if my_power is None:
                exit_reason = "无法识别本队战力"
                self.log_error(exit_reason)
                break
            self.log_info(f"本队战力: {my_power} 万")

            # 2.4 识别所有对手
            opponents = self.get_opponents()
            self.log_info(f"识别到 {len(opponents)} 个对手")
            for o in opponents:
                self.log_info(f"  对手战力 {o['power']} 万 @ y={o['y']}")

            # 2.5 找低战力目标
            target = None
            for opp in opponents:
                if opp['power'] < my_power:
                    target = opp
                    break

            if target is None:
                self.log_info("没有低于自己战力的对手，尝试刷新")
                if not self.wait_click('pointrace_coinfresh',
                                                threshold=0.8, time_out=3):
                    exit_reason = "刷新按钮消失且无低战力对手"
                    self.log_info(exit_reason)
                    break
                self.sleep(2.0)
                continue

            # 2.6 挑战（挑战没成功就重试一次）
            challenged = False
            for try_idx in range(CHALLENGE_RETRY + 1):
                if try_idx:
                    self.log_warning(f"挑战没成功，重试第 {try_idx} 次")

                # 找挑战按钮
                challenge = self.find_challenge_for(target['y'], target['box'])
                if challenge is None:
                    exit_reason = f"未找到战力 {target['power']} 万对应的挑战按钮"
                    self.log_warning(exit_reason)
                    break

                self.log_info(f"选择对手: 战力 {target['power']} 万，点击挑战 "
                              f"({challenge[0]}, {challenge[1]})")
                self.click(challenge[0], challenge[1])
                self.sleep(1.5)

                # 2.7 轮询等待挑战结果
                if self.wait_challenge_result():
                    challenged = True
                    break

            if not challenged:
                exit_reason = f"挑战未成功（最多尝试 {CHALLENGE_RETRY + 1} 次）"
                self.log_error(exit_reason)
                break

            self.sleep(2.0)

        self.log_info(f"循环结束原因: {exit_reason}")

        # ========== 3. 退出 ==========
        self.sleep(0.5)
        if self.wait_click('popu_cancel', threshold=0.8, time_out=3):
            self.log_info("已退出积分赛")
        else:
            self.log_warning("未找到退出按钮")

        self.log_info("积分赛任务结束")

    # ================= 选对手界面 =================

    def ensure_opponent_screen(self, attempts=3):
        """确保当前处在「选对手」界面，返回是否成功。

        判据用 pointrace_personalpower 是否可见 —— 它只在这个界面出现。
        如果看不到它、但能看到 pointrace_challenge，说明还停在上一场结束后的
        挑战界面（打完一场会退回这里），需要**再点一次 pointrace_challenge**
        才会展开对手列表；这正是原来那段逻辑不够稳的地方：

          原写法只在「当下恰好能匹配到 pointrace_challenge」时才点它。
          而战斗刚结束时画面还在切（结算界面/淡出），两个模板可能都匹配不到，
          于是直接跳到读战力 -> 读不到 -> break 掉整个循环，剩下的挑战全丢。

        现在改成：以「personalpower 出现了没有」为准，没出现就尝试点
        challenge 把它点出来，最多试 attempts 轮。
        """
        for i in range(1, attempts + 1):
            if self.find_one(POWER_FEATURE, threshold=0.8):
                return True

            if self.find_one('pointrace_challenge', threshold=0.8):
                self.log_info(f"[选对手] 第 {i} 次：点 pointrace_challenge 展开对手列表")
                if not self.wait_click('pointrace_challenge',
                                                threshold=0.8, time_out=3):
                    self.log_warning(f"[选对手] 第 {i} 次：点击 pointrace_challenge 失败")
                self.sleep(1.5)
                continue

            # 两个都没有：可能是「试试以下变强途径吧」还盖在画面上，
            # 也可能是还在切画面（结算/淡出）—— 先试着点掉提示，再等一下。
            if self.clear_lose_prompt():
                self.log_info(f"[选对手] 第 {i} 次：点掉了「试试以下变强途径吧」，重新看界面")
                continue
            self.log_warning(f"[选对手] 第 {i} 次：既没有 {POWER_FEATURE}，"
                             f"也没有 pointrace_challenge，等待画面切换")
            self.sleep(1.5)

        ok = self.find_one(POWER_FEATURE, threshold=0.8) is not None
        if ok:
            self.log_info("[选对手] 已进入选对手界面")
        return ok

    # ================= 挑战结果轮询 =================

    def wait_challenge_result(self, max_polls=30, interval=2.0):
        """挑战后轮询等待结果：以下任一出现都算这一场结束了。

          * 输了：先出现一个「确定」按钮 -> 点它 -> 出现「试试以下变强途径吧」
            -> 点掉它 -> 回到带 pointrace_challenge 的挑战界面
            （「试试以下变强途径吧」可能连弹多次，所以要循环点到它消失）
          * '当前积分' / '确定' —— 正常结算

        默认 30 次 × 2 秒 ≈ 60 秒。
        """
        for attempt in range(max_polls):
            # 战斗失败：弹「试试以下变强途径吧」，点掉它才会回到挑战界面
            if self.clear_lose_prompt():
                return True

            if self.click_ocr_text("当前积分", time_out=1.0):
                self.log_info(f"第 {attempt + 1} 次轮询识别到'当前积分'")
                self.sleep(1.0)
                if not self.click_ocr_text("确定", time_out=5):
                    self.log_warning("未找到'确定'按钮")
                self.sleep(LOSE_WAIT)
                self.clear_lose_prompt()
                return True

            if self.click_ocr_text("确定", time_out=1.0):
                self.log_info(f"第 {attempt + 1} 次轮询识别到'确定'")
                self.sleep(LOSE_WAIT)
                # 输了的话，点掉「确定」之后才弹「试试以下变强途径吧」，
                # 而且它要淡入一会儿才看得见 —— 所以这里多等几轮。
                self.clear_lose_prompt(wait_loops=LOSE_APPEAR_LOOPS)
                return True

            self.sleep(interval)

        self.log_warning(f"{max_polls} 次轮询内未检测到'当前积分'或'确定'")
        return False

    # ================= 失败提示 =================

    def clear_lose_prompt(self, wait_loops=1):
        """点掉「试试以下变强途径吧」，返回 True 表示这一场确实输了且已处理完。

        输了之后的顺序（用户说明）:
            挑战 -> 输了 -> 出现「确定」-> 点它 -> 出现「试试以下变强途径吧」
            -> 点掉它 -> 回到带 pointrace_challenge 的挑战界面

        ``wait_loops``：先最多等几轮（每轮 1 秒）它出现。
        点掉「确定」之后它要淡入一小会儿才看得见 —— 只查一次会查空，
        于是后面进不去选对手界面（2026-11-12 日志就是这么挂的）。
        """
        # 先等它出现（点「确定」之后需要一点时间才淡入）
        appeared = False
        for _ in range(max(1, wait_loops)):
            if self.has_ocr_text(LOSE_KEYWORD, time_out=1.0):
                appeared = True
                break
        if not appeared:
            return False

        lose_clicks = 0
        for k in range(1, LOSE_MAX_CLICKS + 1):
            if self.should_stop('积分赛挑战'):
                break
            # 先只检测文字（不点它），没有了就退出循环
            if not self.has_ocr_text(LOSE_KEYWORD, time_out=1.0):
                break
            # 点的是**固定坐标**（用户说明：点文字本身不管用）
            self.click_relative(*LOSE_CLICK_REL)
            lose_clicks += 1
            self.log_info(f"第 {k}/{LOSE_MAX_CLICKS} 次点击「试试以下变强途径吧」"
                          f"（这一场没赢）点 rel{LOSE_CLICK_REL}")
            self.sleep(LOSE_WAIT)      # 等 1 秒再回去检测

        if not lose_clicks:
            return False
        if lose_clicks >= LOSE_MAX_CLICKS:
            self.log_warning(f"「试试以下变强途径吧」连点 {LOSE_MAX_CLICKS} 次还在，"
                             f"先继续，交给后面的流程处理")
        else:
            self.log_info(f"「试试以下变强途径吧」已消失（共点了 {lose_clicks} 次）")
        return True

    # ================= 挑战次数检测 =================

    def check_challenge_count_zero(self):
        """OCR 检测'挑战次数'是否为 0/x。返回 True 表示次数为 0"""
        result = self.ocr()
        if not result:
            return False

        for r in result:
            text = self._box_text(r)
            if '挑战次数' in text:
                self.log_info(f"[挑战次数] OCR: '{text}'")
                m = re.search(r'(\d+)\s*/\s*(\d+)', text)
                if m:
                    current = int(m.group(1))
                    if current == 0:
                        return True
                elif self._is_box_like(r):
                    # 数字可能和关键词分开
                    for r2 in result:
                        if not self._is_box_like(r2):
                            continue
                        if abs(r2.y - r.y) < 30 and r2.x > r.x:
                            t2 = self._box_text(r2)
                            m = re.search(r'(\d+)\s*/\s*(\d+)', t2)
                            if m:
                                self.log_info(f"[挑战次数] 相邻OCR: '{t2}'")
                                if int(m.group(1)) == 0:
                                    return True
                                break
        return False

    # ================= 本队战力 =================

    def get_my_power(self):
        """找 pointrace_personalpower 图标，再 OCR 它右侧的数字，返回「万」为单位的值。

        改用模板定位的原因：「本队战力」这四个字用全屏 OCR 找不稳定
        （字体、描边、背景都会影响），而图标是固定图案，模板匹配稳得多；
        数值固定在图标右侧同一行，只需要在图标右边一条窄区域做 OCR，
        既快又不容易读到别的数字。
        """
        for attempt in range(1, POWER_RETRY + 1):
            box = None
            try:
                box = self.find_one(POWER_FEATURE, threshold=0.8)
            except Exception as e:
                self.log_warning(f"[本队战力] 第 {attempt} 次查找图标出错: {e}")

            if box is not None:
                self.log_info(f"[本队战力] 第 {attempt} 次找到 {POWER_FEATURE} "
                              f"({box.x}, {box.y}, {box.width}x{box.height})")
                power = self.read_power_right_of(box)
                if power is not None:
                    return power
            else:
                self.log_warning(f"[本队战力] 第 {attempt} 次没找到 {POWER_FEATURE} 图标")

            if attempt < POWER_RETRY:
                self.sleep(1.0)

        self.log_warning(f"{POWER_RETRY} 次重试后仍未读到本队战力")
        return None

    def read_power_right_of(self, box):
        """在 icon 右侧同一行做 OCR，取出最靠近图标的那个数字。

        取「最靠左」而不是「最长」的数字：数值紧跟在图标右边，
        再往右可能还有别的数字（比如排名），按位置取才不会被带跑。
        """
        w, h = self.width, self.height
        x1 = (box.x + box.width) / w
        x2 = min(1.0, (box.x + box.width * (1 + POWER_REGION_WIDTH_RATIO)) / w)
        y1 = max(0.0, (box.y - box.height * POWER_REGION_PAD_RATIO) / h)
        y2 = min(1.0, (box.y + box.height * (1 + POWER_REGION_PAD_RATIO)) / h)

        self.log_info(f"[本队战力] 在图标右侧 OCR: "
                      f"rel=({x1:.3f},{y1:.3f})->({x2:.3f},{y2:.3f})")
        try:
            result = self.ocr(x1, y1, x2, y2, log=True)
        except Exception as e:
            self.log_warning(f"[本队战力] 右侧区域 OCR 出错: {e}")
            return None

        candidates = []
        for r in (result or []):
            text = self._box_text(r)
            nums = re.findall(r'\d+', text)
            if not nums:
                continue
            candidates.append((getattr(r, 'x', 0), max(nums, key=len), text))

        if not candidates:
            self.log_warning("[本队战力] 图标右侧没读到数字")
            return None

        candidates.sort(key=lambda c: c[0])
        _, number, text = candidates[0]
        self.log_info(f"[本队战力] OCR 原文 '{text}' → {number} 万")
        return int(number)

    # ================= 对手战力 =================

    def get_opponents(self):
        """全屏 OCR 找所有'小队战力xxxx万'，返回带 y 坐标的列表"""
        result = self.ocr()
        if not result:
            return []

        opponents = []
        for r in result:
            text = self._box_text(r)
            if '本队' in text:
                continue
            m = re.search(r'[小认以][队队认]?战力[：:]?\s*(\d+)\s*万', text)
            if not m:
                continue
            if not self._is_box_like(r):
                continue
            power = int(m.group(1))
            opponents.append({
                'power': power,
                'y': r.y + r.height // 2,
                'box': r,
            })
            self.log_info(f"对手战力 OCR 原文: '{text}' @ y={r.y}")

        opponents.sort(key=lambda x: x['y'])
        return opponents

    # ================= 挑战按钮匹配 =================

    def find_challenge_for(self, y_center, enemy_box):
        """
        找到与 enemy 中心 y 最接近、且在 enemy 右侧的挑战按钮。
        """
        result = self.ocr()
        if not result:
            self.log_warning("OCR 无结果")
            return None

        enemy_right = enemy_box.x + enemy_box.width
        best = None
        best_diff = float('inf')

        for r in result:
            if not self._is_box_like(r):
                continue
            text = self._box_text(r)
            if '挑战' not in text:
                continue
            if r.x <= enemy_right:
                continue
            challenge_center_y = r.y + r.height // 2
            diff = abs(challenge_center_y - y_center)
            if diff < best_diff:
                best_diff = diff
                best = r

        if best is None:
            self.log_warning("enemy 右侧没有找到任何'挑战'按钮")
            return None

        max_diff = int(self.height * 0.15)
        if best_diff > max_diff:
            self.log_warning(
                f"最近的'挑战'按钮中心 y 差 {best_diff}px，"
                f"超过 {max_diff}px，放弃点击"
            )
            return None

        click_x = best.x + best.width // 2
        click_y = best.y + best.height // 2
        self.log_info(f"匹配到'挑战': ({click_x}, {click_y})，y 差 {best_diff}px")
        return (click_x, click_y)

    # ================= OCR 工具 =================

    def _box_text(self, box):
        if isinstance(box, str):
            return box
        for attr in ('name', 'text', 'content'):
            v = getattr(box, attr, None)
            if v:
                return str(v)
        return str(box)

    def _is_box_like(self, r):
        return all(hasattr(r, a) for a in ('x', 'y', 'width', 'height'))

    # ================= 通用工具 =================

    def has_ocr_text(self, keyword, time_out=1.0):
        """**只检测**有没有这段文字，不点击。

        click_ocr_text 会顺手把文字点一下；失败提示那个界面要点的不是
        文字本身（用户实测点文字不管用），所以这里拆成一个纯检测的版本。

        ⚠️ 必须用 ``re.compile`` 做**子串**匹配：
        ``wait_ocr(match=[普通字符串])`` 是**精确匹配**，而 OCR 给出的是
        「胜败乃兵家常事」这样的整句，查「胜败乃兵」会永远对不上
        （2026-11-29 日志：字明明在画面上，4 次检查全落空）。
        """
        boxes = self.wait_ocr(match=[re.compile(keyword)], time_out=time_out)
        return bool(boxes)

    def click_ocr_text(self, keyword, time_out=0.5):
        boxes = self.wait_ocr(match=[keyword], time_out=time_out)
        if boxes:
            box = boxes[0] if isinstance(boxes, list) else boxes
            self.click_box(box)
            return True
        return False

    def swipe_find(self, feature, max_swipes=4, click=False):
        """
        先检查当前画面，没有才左右滑动查找。
        """
        self.log_info(f"[滑动查找] 检查当前画面是否有 '{feature}'")
        box = self.find_one(feature, threshold=0.8)
        if box:
            self.log_info(f"[滑动查找] 当前画面已找到 '{feature}'，无需滑动")
            return self._stable_click(feature, box, click)

        self.log_info(f"[滑动查找] 当前画面没找到，开始向左滑")
        for i in range(max_swipes):
            self.swipe_relative(0.85, 0.5, 0.15, 0.5, duration=0.3)
            self.sleep(0.7)
            box = self.find_one(feature, threshold=0.8)
            if box:
                self.log_info(f"[滑动查找] 左滑 {i+1} 次后找到 '{feature}'")
                return self._stable_click(feature, box, click)

        self.log_info(f"[滑动查找] 左滑到底仍未找到，开始向右滑回")
        for i in range(max_swipes * 2):
            self.swipe_relative(0.15, 0.5, 0.85, 0.5, duration=0.3)
            self.sleep(0.7)
            box = self.find_one(feature, threshold=0.8)
            if box:
                self.log_info(f"[滑动查找] 右滑 {i+1} 次后找到 '{feature}'")
                return self._stable_click(feature, box, click)

        self.log_warning(f"[滑动查找] 左右滑遍仍未找到 '{feature}'")
        return None

    def _stable_click(self, feature, box, click):
        """找到后等画面稳定，再识别一次，位置没变才点击"""
        self.sleep(0.5)
        box2 = self.find_one(feature, threshold=0.8)
        if box2 is None:
            self.log_warning(f"'{feature}' 第二次识别丢失，放弃点击")
            return None

        dx = abs(box2.x - box.x)
        dy = abs(box2.y - box.y)
        threshold_x = int(self.width * 0.01)
        threshold_y = int(self.height * 0.01)

        if dx > threshold_x or dy > threshold_y:
            self.log_warning(
                f"'{feature}' 位置仍在变化 (dx={dx}, dy={dy})，再等一次"
            )
            self.sleep(0.5)
            box3 = self.find_one(feature, threshold=0.8)
            if box3 is None:
                return None
            box2 = box3

        self.log_info(f"'{feature}' 位置已稳定: ({box2.x}, {box2.y})")
        if click:
            self.click_box(box2)
        return box2

    def click_relative(self, rel_x, rel_y):
        x = int(self.width * rel_x)
        y = int(self.height * rel_y)
        self.click(x, y)

    def swipe_relative(self, rel_x1, rel_y1, rel_x2, rel_y2, duration=0.3):
        x1 = int(self.width * rel_x1)
        y1 = int(self.height * rel_y1)
        x2 = int(self.width * rel_x2)
        y2 = int(self.height * rel_y2)
        self.swipe(x1, y1, x2, y2, duration=duration)