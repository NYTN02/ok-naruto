"""发布质量门禁测试。

CI（.github/workflows/build.yml 的 "Run tests" 步骤）会在打包前跑 tests/ 下所有
用例，**任何失败都会中断发布**。所以这里的用例刻意做到：

  * 不依赖模拟器 / 游戏窗口（CI 上没有模拟器）；
  * 快、确定、可重复；
  * 覆盖真正容易写错、而且一写错就在用户手里才炸的地方：
      - 模板名写错（会抛 FeatureSet: xxx not found in featureDict）
      - 一键日常引用了没注册的任务
      - 战斗布局档案缺按钮 / 半径范围写反
      - 配置文件里的坐标字符串解析不了

这些坑前面都真实踩过，所以固化成用例。
"""

import ast
import glob
import json
import os
import pathlib
import re
import tempfile
import unittest

try:
    import yaml
except ImportError:  # pyyaml 只是打包配置检查用，缺了不该让整个门禁挂掉
    yaml = None

import src.config as app_config
from src.tasks.combat_ui import (
    CORE_BUTTONS,
    DEFAULT_LAYOUT,
    LAYOUT_PROFILES,
    layout_to_config,
    parse_layout,
)
from src.tasks.daily_task import DAILY_TASKS, DailyTask
from src.tasks.coinorgin_task import CoinOrginTask
from src.tasks.guide_nav import (
    GUIDE_LISTBOTTOM,
    GUIDE_LISTTOP,
    GUIDE_SCROLL_AFTER,
    GUIDE_SCROLL_DOWN_FROM_Y,
    GUIDE_SCROLL_DOWN_TO_Y,
    GUIDE_SCROLL_MAX,
    GUIDE_SCROLL_UP_FROM_Y,
    GUIDE_SCROLL_UP_TO_Y,
    GUIDE_SCROLL_X,
    GUIDE_STUCK_TOLERANCE,
    GuideNavTask,
)
from src.tasks.mission_task import ACCEPT_ATTEMPTS, MissionTask
from src.tasks.page_nav import (
    CANCEL_FEATURES,
    CLICK_ANYWHERE_PATTERNS,
    MAIN_PAGE_FEATURE,
    PageNavTask,
)
from src.tasks.pointrace_task import CHALLENGE_RETRY, ENTRY_RETRY, PointRaceTask
from src.tasks.qiandao_task import QianDaoTask
from src.tasks.team_praytask import COINPRAY_ATTEMPTS, COINPRAY_INTERVAL
from src.tasks.teamfight_task import TeamFightTask

COCO_PATH = os.path.join('assets', 'coco_annotations.json')

# 「回到主页面」和日常任务入口依赖的关键模板，缺一个就会在运行时才炸
REQUIRED_FEATURES = [
    MAIN_PAGE_FEATURE,      # main_adventure
    'main_coinorign',       # 丰饶之间入口
    'main_coin_icon',       # 铜币
    'coin_freetoget',
    'coin_cancel',
    'popu_cancel',
    # 每日签到（src/tasks/qiandao_task.py）
    'main_activity',           # 主界面右上角活动入口
    'activity_qiandao',        # 每月签到面板里的签到按钮
    'activity_qiandaocancel',  # 签到面板的关闭按钮
    # 积分赛（src/tasks/pointrace_task.py）：本队战力靠这个图标定位，
    # 读不到它就取不到数值，整个挑战流程都走不下去
    'pointrace_personalpower',
    # 「指南」入口（src/tasks/guide_nav.py）：
    # 任务集会所 / 排行榜 / 积分赛 / 小队突袭 / 丰饶之间 全靠它进入，
    # 缺任何一个都会让对应任务直接进不去（原来是在主页找 main_* 图标，
    # 每个玩家主页背景不同会匹配不到，所以统一改走指南）
    'main_guide', 'guide_cancel',
    'guide_mission', 'guide_missiongo',
    'guide_ranklist', 'guide_ranklistgo',
    'guide_pointrace', 'guide_pointracego',
    'guide_teamfight', 'guide_teamfightgo',
    'guide_coinorign', 'guide_coinorigngo',
    # 指南列表的两端标志物：判断还能不能往某个方向滑
    'guide_listtop', 'guide_listbottom',
    # 组织祈福的新入口（主页面 main_reward -> 每日任务 -> reward_teampray）
    'main_reward', 'reward_teampray',
]


def load_feature_names():
    with open(COCO_PATH, encoding='utf-8') as f:
        coco = json.load(f)
    return {c['name'] for c in coco['categories']}


class TestFeatureNames(unittest.TestCase):
    """模板名必须真实存在。

    踩过的坑：写了 'coinorign_challenge'，运行时才抛
    ValueError: FeatureSet: coinorign_challenge not found in featureDict。
    """

    @classmethod
    def setUpClass(cls):
        cls.names = load_feature_names()

    def test_coco_file_valid(self):
        self.assertTrue(os.path.isfile(COCO_PATH), f'找不到 {COCO_PATH}')
        self.assertTrue(self.names, 'coco_annotations.json 里没有任何分类')

    def test_page_nav_features_exist(self):
        missing = [n for n in CANCEL_FEATURES if n not in self.names]
        self.assertEqual([], missing, f'page_nav 引用了不存在的模板: {missing}')

    def test_required_features_exist(self):
        missing = [n for n in REQUIRED_FEATURES if n not in self.names]
        self.assertEqual([], missing, f'任务依赖的模板不存在: {missing}')


class TestCombatLayout(unittest.TestCase):
    def test_profiles_cover_core_buttons(self):
        for profile, (layout, radii) in LAYOUT_PROFILES.items():
            for btn in CORE_BUTTONS:
                self.assertIn(btn, layout, f'布局档案 {profile} 缺少 {btn} 的先验坐标')
                self.assertIn(btn, radii, f'布局档案 {profile} 缺少 {btn} 的半径范围')

    def test_default_layout_comes_from_a_real_profile(self):
        # 兜底布局必须等于某个真实档案，否则识别失败时会点到别的位置
        profile_layouts = [layout for layout, _ in LAYOUT_PROFILES.values()]
        self.assertTrue(
            any(DEFAULT_LAYOUT == layout for layout in profile_layouts),
            'DEFAULT_LAYOUT 与任何布局档案都不一致',
        )

    def test_parse_layout_accepts_config_strings(self):
        layout = parse_layout({'普攻': '0.88,0.752', '一技能': [0.733, 0.558]})
        self.assertAlmostEqual(0.88, layout['普攻'][0], places=3)
        self.assertAlmostEqual(0.752, layout['普攻'][1], places=3)
        self.assertAlmostEqual(0.733, layout['一技能'][0], places=3)

    def test_parse_layout_ignores_junk(self):
        # 全局配置里混了非坐标的键（例如「玩法」）时不能污染布局
        layout = parse_layout({
            '玩法': '自动',
            '坏值': 'abc',
            '越界': '2.0,0.5',
            '空值': None,
        })
        for key in ('玩法', '坏值', '越界', '空值'):
            self.assertNotIn(key, layout)

    def test_layout_config_round_trip(self):
        back = parse_layout(layout_to_config(DEFAULT_LAYOUT))
        for name, (x, y) in DEFAULT_LAYOUT.items():
            self.assertAlmostEqual(x, back[name][0], places=3)
            self.assertAlmostEqual(y, back[name][1], places=3)

    def test_radius_ranges_are_ordered(self):
        for profile, (_, radii) in LAYOUT_PROFILES.items():
            for btn, (lo, hi) in radii.items():
                self.assertLess(lo, hi, f'{profile}.{btn} 的半径范围写反了')


class TestDailyTask(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # config 里 onetime_tasks 是 [模块路径, 类名] 的字符串对
        cls.registered = {name for _, name in app_config.config['onetime_tasks']}

    def test_daily_task_registered(self):
        self.assertIn(DailyTask.__name__, self.registered,
                      '一键日常没有注册到 config.onetime_tasks')

    def test_every_sub_task_registered(self):
        missing = [cls.__name__ for cls, _ in DAILY_TASKS
                   if cls.__name__ not in self.registered]
        self.assertEqual([], missing, f'一键日常引用了未注册的任务: {missing}')

    def test_labels_unique(self):
        labels = [label for _, label in DAILY_TASKS]
        self.assertEqual(len(labels), len(set(labels)), '一键日常存在重名任务')

    def test_run_order_is_expected(self):
        """固定执行顺序，改顺序时这条会提醒你同步改文档和说明。"""
        expected = [
            '每日签到', '领取铜币', '任务集会所', '积分赛', '好友体力赠送与收取',
            '排行榜点赞', '组织祈福', '小队突袭', '领取一乐拉面', '精英副本',
            '招募', '丰饶之间', '每日分享', '每日活跃奖励',
        ]
        self.assertEqual(expected, [label for _, label in DAILY_TASKS])

    def test_dev_only_tasks_not_shipped(self):
        """开发 / 演示用任务不应出现在正式包里。

        若确实要把它们放出来，请连同这条用例一起改掉。
        """
        for name in ('TestTask', 'DebugSendKeyTask', 'DebugKeyTask', 'MyOneTimeTask'):
            self.assertNotIn(name, self.registered,
                             f'{name} 是开发/演示用任务，不应注册到发布版 config')


class TestPackagingConfig(unittest.TestCase):
    """打包配置的完整性。

    踩过的坑：pyappify 的 apply_profile_inheritance() 只从 profiles[0] 继承字段：
        if profile.requires_python.is_empty():
            profile.requires_python = first_profile.requires_python.clone()
    后面的 profile 可以省略字段，但**第一条必须写全**。
    当时把带全字段的 China profile 注释掉、只留精简版 Global，
    于是 Global 成了 profiles[0] 且 requires_python 为空，
    GitHub Actions 卡在「安装 Python」失败，白白发了一次版。
    """

    # profiles[0] 必须显式给出的字段（空值就等于没配）
    REQUIRED_FIRST_PROFILE_FIELDS = (
        'name', 'git_url', 'main_script', 'requirements',
        'requires_python', 'pip_args',
    )

    @classmethod
    def setUpClass(cls):
        path = os.path.join('pyappify.yml')
        if yaml is None:
            raise unittest.SkipTest('未安装 pyyaml，跳过打包配置检查')
        with open(path, encoding='utf-8') as f:
            cls.cfg = yaml.safe_load(f)

    def test_first_profile_is_complete(self):
        profiles = self.cfg.get('profiles') or []
        self.assertTrue(profiles, 'pyappify.yml 里没有任何 profile')
        first = profiles[0]
        missing = []
        for field in self.REQUIRED_FIRST_PROFILE_FIELDS:
            value = first.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.append(field)
        self.assertEqual(
            [], missing,
            f'pyappify.yml 的 profiles[0] 缺少必需字段 {missing}；'
            f'它不会从别的 profile 继承，缺失会导致打包失败',
        )

    def test_every_profile_declares_its_own_git_url(self):
        """每个 profile 必须**显式**写 git_url。

        pyappify 的 apply_profile_inheritance() 对空字段会继承 profiles[0]：
            if profile.git_url.is_empty() { profile.git_url = first_profile.git_url }
        如果 China profile 漏写 git_url，它会静默继承 Global 的
        GitHub 更新库地址 —— 包名还叫 China，更新源却指向 GitHub，
        国内镜像就白做了，而且很难发现。
        """
        for profile in self.cfg.get('profiles') or []:
            name = profile.get('name')
            url = profile.get('git_url')
            self.assertTrue(
                url and str(url).strip(),
                f'profile "{name}" 没有显式写 git_url；'
                f'它会继承 profiles[0] 的地址，可能导致更新源指错',
            )
            self.assertIn('://', str(url), f'profile "{name}" 的 git_url 不像个地址: {url!r}')

    def test_icon_files_exist(self):
        # pyappify-action 要求 icons/ 里同时有 icon.ico 和 icon.png
        for name in ('icons/icon.ico', 'icons/icon.png'):
            self.assertTrue(os.path.isfile(name), f'缺少图标文件 {name}')

    def test_license_file_present_and_is_agpl(self):
        """LICENSE 必须在，且确实是 AGPL-3.0 全文。

        AGPL 要求分发时附带许可证，所以 deploy.txt 里也要同步它。
        """
        self.assertTrue(os.path.isfile('LICENSE'), '缺少 LICENSE 文件')
        with open('LICENSE', encoding='utf-8') as f:
            text = f.read()
        self.assertIn('GNU AFFERO GENERAL PUBLIC LICENSE', text)
        self.assertIn('Version 3', text)
        # AGPL 区别于 GPL 的关键条款（通过网络提供服务也要提供源码）
        self.assertIn('Remote Network Interaction', text)
        # 许可证必须随代码一起分发给用户
        self.assertIn('LICENSE', open('deploy.txt', encoding='utf-8').read().split())

    def test_profile_names_unique(self):
        names = [p.get('name') for p in self.cfg.get('profiles') or []]
        self.assertEqual(len(names), len(set(names)), 'pyappify.yml 有重名 profile')

    def test_app_name_is_ascii(self):
        # pyappify 的 name 会进文件名，README 明确写了 English only
        name = self.cfg.get('name') or ''
        self.assertTrue(name.isascii(), f'pyappify.yml 的 name 必须是纯英文: {name!r}')


class TestWorkflowReleaseBody(unittest.TestCase):
    """Release 正文由工作流自动生成，这里守住它的接线不能断。

    背景：正文原来是手写的固定清单，而 pyappify 后来悄悄多产出了
    online-setup.exe 和 win32_sha256.txt —— 手写清单不知道，于是这两个
    文件在 Release 页面上被漏掉了很久。现在改成「枚举实际产物」生成，
    并加这个用例防止有人改回手写、或把接线改错。
    """

    WORKFLOW = os.path.join('.github', 'workflows', 'build.yml')

    @classmethod
    def setUpClass(cls):
        if yaml is None:
            raise unittest.SkipTest('没有 pyyaml，跳过工作流检查')
        with open(cls.WORKFLOW, encoding='utf-8') as f:
            cls.cfg = yaml.safe_load(f)
        cls.steps = cls.cfg['jobs']['build']['steps']
        cls.names = [s.get('name') for s in cls.steps]

    def _step(self, name):
        for s in self.steps:
            if s.get('name') == name:
                return s
        return None

    def test_run_tests_retries_once(self):
        """测试文件失败后必须自动重跑一次，两次都失败才判定失败。

        原因：TestMain 会拉起完整的 ok-script 栈（Qt + OCR），在 CI 上会偶发
        无声崩溃（连 "Ran N tests" 都不打印），重跑即过 —— v0.1.6 因此误拦过一次发布。
        重试一次消除环境偶发，确定性失败重跑仍会失败、照样被拦。
        """
        step = self._step('Run tests')
        self.assertIsNotNone(step, '缺少 Run tests 步骤')
        script = step['run']
        # 只看会执行的代码行：注释里解释了为什么重试，不该算数
        code = '\n'.join(ln for ln in script.splitlines() if not ln.strip().startswith('#'))
        self.assertIn('$maxAttempts', code, '没有重试次数变量')
        self.assertIn('$maxAttempts = 2', code, '重试次数应为 2（首次 + 重试 1 次）')
        self.assertIn('-le $maxAttempts', code, '没有用 $maxAttempts 控制循环')
        self.assertIn('failed, retrying', code, '没有输出重试提示')
        self.assertIn('after $maxAttempts attempts', code, '最终报错应说明尝试了几次')

    def test_run_tests_still_fails_on_persistent_failure(self):
        """重试不能把门禁变成"永远通过"：两次都失败必须 throw。"""
        step = self._step('Run tests')
        code = '\n'.join(ln for ln in step['run'].splitlines()
                         if not ln.strip().startswith('#'))
        self.assertIn('$failed +=', code, '没有累计失败文件')
        self.assertIn('throw "Tests failed in:', code, '两次都失败时没有中断构建')

    def test_generator_step_exists_and_precedes_release(self):
        self.assertIn('Build Release Body', self.names, '缺少生成 Release 正文的步骤')
        self.assertIn('Release', self.names)
        self.assertLess(
            self.names.index('Build Release Body'), self.names.index('Release'),
            '生成正文的步骤必须排在 Release 之前，否则 Release 读不到文件',
        )

    def test_release_uses_body_path_not_inline_body(self):
        rel = self._step('Release')['with']
        self.assertNotIn(
            'body', rel,
            'Release 又用回了手写的 body —— 手写清单会漏掉新产物，'
            '请改回 body_path: release_body.md',
        )
        self.assertEqual('release_body.md', rel.get('body_path'))

    def test_generator_gets_all_needed_env(self):
        gen = self._step('Build Release Body')
        self.assertEqual('pwsh', gen.get('shell'))
        missing = {'TAG', 'REPO', 'START_TAG', 'END_TAG', 'CHANGES'} - set(gen.get('env') or {})
        self.assertEqual(set(), missing, f'生成步骤缺少 env: {sorted(missing)}')

    def test_generator_enumerates_artifacts_instead_of_hardcoding(self):
        """必须枚举产物目录，且对认不出的产物有兜底文案。"""
        script = self._step('Build Release Body')['run']
        self.assertIn('Get-ChildItem', script, '生成脚本没有枚举产物目录')
        self.assertIn('pyappify_dist', script)
        self.assertIn(
            '待补充', script,
            '认不出的产物没有兜底说明，将来新增产物又会被静默漏掉',
        )
        # 写入必须显式无 BOM：PS 5.1 的 Out-File -Encoding utf8 会带 BOM，
        # BOM 混进 markdown 会影响渲染。
        # 只看真正会执行的代码行 —— 脚本注释里解释了为什么不用 Out-File，
        # 那几行不该算数（一开始就是这么误判的）。
        code_lines = [ln for ln in script.splitlines() if not ln.strip().startswith('#')]
        code = '\n'.join(code_lines)
        self.assertIn('UTF8Encoding($false)', code, '写入没有显式指定 UTF-8 无 BOM')
        self.assertNotIn(
            'Out-File', code,
            '又在代码里用了 Out-File -Encoding utf8（PS 5.1 会写 BOM），请用 WriteAllText',
        )


class TestDailyTaskHardening(unittest.TestCase):
    """一键日常里各任务的「重试 / 兜底」行为。

    这些是照着实战反馈加的：
      * 任务集会所接取失败 -> 回主页重跑，重试 2 次后跳过
      * 小队突袭 / 丰饶之间遇到「点击任意位置关闭」-> 点掉并退回主页面
      * 积分赛挑战失败 -> 重试一次
      * 组织祈福点 team_coinpray -> 隔 2 秒重试，最多 3 次
    用例守的是常量和接口约定，避免以后被无声改掉。
    """

    def test_click_anywhere_patterns(self):
        """关键词要能命中常见写法，又不能误命中普通按钮文字。"""
        for text in ('点击任意位置关闭', '任意位置关闭', '点击任意位置继续', '请点击任意位置关闭'):
            self.assertTrue(
                any(p.search(text) for p in CLICK_ANYWHERE_PATTERNS),
                f'「{text}」应该被识别为「任意位置关闭」提示',
            )
        for text in ('点击任意对手', '任意门', '关闭', '确定', '挑战', '确定'):
            self.assertFalse(
                any(p.search(text) for p in CLICK_ANYWHERE_PATTERNS),
                f'「{text}」不该被当成「任意位置关闭」提示（会误点）',
            )

    def test_page_nav_exposes_click_anywhere_helpers(self):
        for name in ('find_click_anywhere', 'dismiss_click_anywhere'):
            self.assertTrue(callable(getattr(PageNavTask, name, None)),
                            f'PageNavTask 缺少 {name}')

    def test_tasks_that_need_page_nav_inherit_it(self):
        """要退回主页面的任务必须继承 PageNavTask（或它的子类）。"""
        for cls in (MissionTask, TeamFightTask, CoinOrginTask, QianDaoTask):
            self.assertTrue(
                issubclass(cls, PageNavTask),
                f'{cls.__name__} 需要 back_to_main / dismiss_click_anywhere，'
                f'必须继承 PageNavTask',
            )

    def test_mission_single_phase_flow(self):
        """任务集会所：**一次进入**里先领奖再接取（不再分两阶段）。

        用户指定的流程：
            进入 -> 循环领奖（没有「可领取」或出现 mission_none 就结束）
                 -> 接着接取任务
            接取没成功 -> 回主页面重新进入再试（ACCEPT_ATTEMPTS 次）
        """
        from src.tasks.mission_task import (
            ACCEPT_ATTEMPTS,
            CLOSE_REL,
            MISSION_NONE,
            MissionTask,
        )
        self.assertEqual(3, ACCEPT_ATTEMPTS, '接取最多尝试 3 次（首次 + 重试 2 次）')
        self.assertEqual('mission_none', MISSION_NONE)
        self.assertEqual((0.952, 0.051), CLOSE_REL, '展示界面右上角关闭位置')
        for name in ('enter_mission_hall', 'exit_mission_hall',
                     'collect_rewards', 'accept_missions'):
            self.assertTrue(callable(getattr(MissionTask, name, None)), f'缺少 {name}')

        with open('src/tasks/mission_task.py', encoding='utf-8') as f:
            src2 = f.read()
        run_body = src2.split('def collect_rewards')[0]        # 只看 run()
        # 不再是两阶段
        self.assertNotIn('阶段 1', run_body, '不该再有"阶段 1 只领奖"')
        self.assertNotIn('阶段 2', run_body, '不该再有"阶段 2 接取"')
        # 领奖在接取之前，且在**同一轮**里
        self.assertLess(run_body.index('self.collect_rewards()'),
                        run_body.index('self.accept_missions()'),
                        '必须先领奖再接取')
        body = src2.split('def collect_rewards')[1].split('def enter_mission_hall')[0]
        # 两种结束信号
        self.assertIn('MISSION_NONE', body, '没有检查 mission_none')
        self.assertIn('可领取', body, '没有检测「可领取」')
        # ★ 关键：画面没变化时不能盲点屏幕中心
        self.assertIn('screen_changed(', body, '没有检测画面变化')
        self.assertIn('不盲点', body, '没有"画面没变就不盲点"的保护')
        self.assertNotIn('click_relative(0.5, 0.5)', body,
                         '还在盲点屏幕中心 —— 会误点到任务条目上')
        self.assertIn('CLOSE_REL', body, '没有用固定的右上角关闭位置')

    def test_pointrace_entry_retry(self):
        """积分赛：没检测到并点到「挑战」时，回主页面重进，只重试一次。"""
        self.assertEqual(1, ENTRY_RETRY, '积分赛进入失败应只重试 1 次')
        with open('src/tasks/pointrace_task.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('ENTRY_RETRY', src)
        self.assertIn('ensure_opponent_screen()', src)
        # 重试循环必须存在并受 ENTRY_RETRY 控制
        self.assertIn('range(ENTRY_RETRY + 1)', src,
                      '没有用 ENTRY_RETRY 控制进入重试')

    def test_pointrace_challenge_retry(self):
        self.assertEqual(1, CHALLENGE_RETRY, '积分赛挑战失败应额外重试 1 次')
        self.assertTrue(callable(getattr(PointRaceTask, 'wait_challenge_result', None)))

    def test_pointrace_returns_to_opponent_screen(self):
        """一场打完后游戏会退回 pointrace_challenge 界面，必须再点一次它
        才能展开对手列表（pointrace_personalpower 才会出现）。

        原来只在「当下恰好匹配到 pointrace_challenge」时才点，画面还在切换时
        两个模板都匹配不到 -> 读战力失败 -> break 掉整个循环，剩下的挑战全丢。
        现在统一走 ensure_opponent_screen()，这里守两件事：
        """
        self.assertTrue(callable(getattr(PointRaceTask, 'ensure_opponent_screen', None)),
                        '缺少 ensure_opponent_screen')
        with open('src/tasks/pointrace_task.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('ensure_opponent_screen()', src, 'run() 里没有调用 ensure_opponent_screen()')

    def test_windows_config_has_no_exe_filter(self):
        """windows 段不能出现 exe/title 过滤。

        ok-script 的 DeviceManager.update_capture() 只要看到这些键就会
        reset_selected_hwnd，并把 preferred 改写成 pc_<hwnd> 窗口设备
        （device=windows, capture=windows）—— 后果是每次进设置都要重选设备，
        而且失去 ipc（点击落不到游戏上）。代价远大于「列表好看一点」。
        """
        win = app_config.config.get('windows') or {}
        for key in ('exe', 'title', 'hwnd_class', 'top_hwnd_class', 'selected_hwnd'):
            self.assertNotIn(
                key, win,
                f'windows 段出现了 {key}：会触发 update_capture 重置设备选择，'
                f'导致每次都要重选模拟器设备、并失去 ipc',
            )

    def test_coinpray_retry(self):
        self.assertEqual(3, COINPRAY_ATTEMPTS, 'team_coinpray 应最多点 3 次')
        self.assertEqual(2.0, COINPRAY_INTERVAL, 'team_coinpray 重试间隔应为 2 秒')

    def test_coinorgin_handles_click_anywhere(self):
        """丰饶之间的战斗循环里保留了「点击任意位置关闭」的兜底处理。

        （小队突袭那边已经改成盯 teamfight_win 了，不再用这个，见
          test_teamfight_flow_uses_teamfight_win）
        """
        with open('src/tasks/coinorgin_task.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('dismiss_click_anywhere()', src,
                      'coinorgin 没有调用 dismiss_click_anywhere()')

    def test_teamfight_flow_uses_teamfight_win(self):
        """小队突袭：结算盯 teamfight_win，打完用 teamfight_teamhelp 判断能否继续。

        关键点：打完一场回到的是**小队突袭界面**（teamfight_teamhelp 在那），
        不是主界面 —— 所以不能再用 main_teamfight 当判据。这是实测踩过的坑。
        """
        import src.tasks.teamfight_task as tf
        self.assertEqual('teamfight_win', tf.TEAMFIGHT_WIN)
        self.assertEqual(2, tf.MAX_ROUNDS, '最多打两场')
        self.assertTrue(callable(getattr(tf.TeamFightTask, 'settle_teamfight_win', None)))
        for name in ('claim_rewards', 'prepare_and_start_battle', 'exit_with_popu_cancel'):
            self.assertTrue(callable(getattr(tf.TeamFightTask, name, None)), f'缺少 {name}')
        with open('src/tasks/teamfight_task.py', encoding='utf-8') as f:
            src = f.read()
        run_body = src.split('def claim_rewards')[0]        # 只看 run()
        self.assertIn('settle_teamfight_win()', run_body, '第 7 步没有走 settle_teamfight_win')
        self.assertIn("'teamfight_teamhelp'", run_body, '没有用 teamfight_teamhelp 判断能否继续')
        self.assertIn('range(MAX_ROUNDS)', run_body, '没有按 MAX_ROUNDS 控制场次')
        self.assertIn('detect_no_teamfight_chance()', run_body, '没有检查收益次数')
        # 不该再有等主界面入口的逻辑
        self.assertNotIn('wait_for_main_teamfight', src,
                         '旧的 wait_for_main_teamfight 应该已经被 settle_teamfight_win 取代')
        # 不该再有"用 main_teamfight 当判据"的调用
        # （注意只能查调用写法：docstring 里为了说明原因提到了这个词）
        self.assertNotIn("find_one('main_teamfight'", run_body,
                         'run() 里还在用 main_teamfight 当判据')
        self.assertNotIn('find_one("main_teamfight"', run_body,
                         'run() 里还在用 main_teamfight 当判据')


class TestGuideEntry(unittest.TestCase):
    """「指南」入口重构（src/tasks/guide_nav.py）。

    背景：每个玩家的主页面背景都不同，直接匹配 main_team / main_mission /
    main_pointrace 这些主页图标经常失败。改成统一走「指南」列表：
    点 main_guide -> 在固定锚点滑动找 guide_xxx -> 点它 -> 点 guide_xxxgo。

    这个重构牵动 5 个任务 + 1 个组织祈福新入口，容易漏改，所以固化成用例。
    """

    # 任务 -> (条目模板, 前往按钮模板)，必须和任务文件里的常量一致
    GUIDE_TASKS = {
        'mission_task': ('guide_mission', 'guide_missiongo'),
        'ranklist_task': ('guide_ranklist', 'guide_ranklistgo'),
        'pointrace_task': ('guide_pointrace', 'guide_pointracego'),
        'teamfight_task': ('guide_teamfight', 'guide_teamfightgo'),
        'coinorgin_task': ('guide_coinorign', 'guide_coinorigngo'),
    }

    def test_guide_constants(self):
        """滑动手势是需求里明确规定的两条固定起止线。"""
        from src.tasks.guide_nav import GUIDE_CANCEL, GUIDE_ENTRY
        self.assertEqual('main_guide', GUIDE_ENTRY)
        self.assertEqual('guide_cancel', GUIDE_CANCEL)
        self.assertAlmostEqual(0.100, GUIDE_SCROLL_X, places=3)
        # 往下找：按住 0.777 滑到 0.325
        self.assertAlmostEqual(0.777, GUIDE_SCROLL_DOWN_FROM_Y, places=3)
        self.assertAlmostEqual(0.325, GUIDE_SCROLL_DOWN_TO_Y, places=3)
        # 往上找：按住 0.325 滑到 0.777
        self.assertAlmostEqual(0.325, GUIDE_SCROLL_UP_FROM_Y, places=3)
        self.assertAlmostEqual(0.777, GUIDE_SCROLL_UP_TO_Y, places=3)
        # 两个方向各最多 20 次
        self.assertEqual(20, GUIDE_SCROLL_MAX)
        # 往下找 = 手指往上拖（终点 y 更小）；往上找相反
        self.assertLess(GUIDE_SCROLL_DOWN_TO_Y, GUIDE_SCROLL_DOWN_FROM_Y,
                        '往下找必须是手指往上拖（终点 y 更小）')
        self.assertGreater(GUIDE_SCROLL_UP_TO_Y, GUIDE_SCROLL_UP_FROM_Y,
                           '往上找必须是手指往下拖（终点 y 更大）')

    def test_all_guide_tasks_inherit_and_declare_matching_templates(self):
        import importlib
        for mod_name, (item, go) in self.GUIDE_TASKS.items():
            mod = importlib.import_module(f'src.tasks.{mod_name}')
            self.assertEqual(item, mod.GUIDE_ITEM,
                             f'{mod_name}.GUIDE_ITEM 应为 {item}')
            self.assertEqual(go, mod.GUIDE_GO,
                             f'{mod_name}.GUIDE_GO 应为 {go}')
            # 拿到 enter_guide 才可能走指南入口
            cls = next(
                v for k, v in vars(mod).items()
                if isinstance(v, type) and k.endswith('Task') and k != 'GuideNavTask'
            )
            self.assertTrue(issubclass(cls, GuideNavTask),
                            f'{cls.__name__} 必须继承 GuideNavTask 才能用 enter_guide')
            with open(f'src/tasks/{mod_name}.py', encoding='utf-8') as f:
                src = f.read()
            self.assertIn('enter_by_mode(', src,
                          f'{mod_name} 没有调用 enter_guide()，入口没真正改过来')
            # 旧的主页图标入口不应该还在用
            self.assertNotIn(f"swipe_find('main_", src,
                             f'{mod_name} 还在用 swipe_find 找 main_* 入口，应改走指南')

    def test_teampray_uses_ocr_entry(self):
        """组织祈福入口：OCR 找「组织祈福」，点它正下方的「立刻前往」。

        原来是找 reward_teampray 模板再点它下方的按钮，改成 OCR 认文字
        （列表条目本身就是文字，比模板稳）；模板保留作兜底。
        """
        import src.tasks.team_praytask as tp
        self.assertEqual('main_reward', tp.REWARD_ENTRY)
        self.assertEqual('组织祈福', tp.TEAMPRAY_TEXT)
        self.assertEqual('立刻前往', tp.GO_TEXT)
        self.assertEqual('reward_teampray', tp.TEAMPRAY_ITEM, '模板应保留作兜底')
        self.assertTrue(issubclass(tp.TeamPrayTask, GuideNavTask))
        with open('src/tasks/team_praytask.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('enter_teampray', src)
        self.assertIn('click_below(', src, '没有用 click_below 点条目正下方的按钮')
        # OCR 优先、模板兜底
        finder = src.split('def find_teampray_on_screen')[1]
        self.assertLess(finder.index('self.ocr('), finder.index('_safe_find_one('),
                        'find_teampray_on_screen 应该先 OCR 再退回模板')
        self.assertIn('TEAMPRAY_PATTERN', src)
        self.assertNotIn("swipe_find('main_team'", src, '还在用旧的 main_team 入口')

    def test_share_retry_flow(self):
        """每日分享：进分享页面 -> 点 personal_share 最多 3 次（各等 1 秒看 share_qq）
        -> 不出现就回主页面重试 2 次。

        注意**内层循环是围绕 personal_share 的**，分享入口一轮只点一次
        （之前实现错成"点 3 次分享入口"了）。
        一键日常跑的就是同一个 ShareTask，所以行为一致。
        """
        from src.tasks.page_nav import PageNavTask
        from src.tasks.share_task import (
            PERSONAL_SHARE_CLICKS,
            PERSONAL_SHARE_WAIT,
            SHARE_ENTRY_REL,
            SHARE_RETRY,
            SHARE_TARGETS,
            ShareTask,
        )
        self.assertEqual(3, PERSONAL_SHARE_CLICKS, '每轮应点 3 次 personal_share')
        self.assertEqual(1.0, PERSONAL_SHARE_WAIT, '每次点完应等 1 秒再检测分享渠道')
        self.assertEqual(2, SHARE_RETRY, '回主页面重试次数应为 2')
        self.assertEqual((0.068, 0.068), SHARE_ENTRY_REL)
        # 分享渠道：QQ 和微信都要支持
        self.assertIn('share_qq', SHARE_TARGETS, '没有 QQ 分享')
        self.assertIn('share_wechat', SHARE_TARGETS, '没有微信分享')
        self.assertTrue(issubclass(ShareTask, PageNavTask),
                        'ShareTask 必须继承 PageNavTask 才能 back_to_main')
        for name in ('run_once', 'finish_share', 'click_share_target', 'should_stop'):
            self.assertTrue(callable(getattr(ShareTask, name, None)), f'缺少 {name}')

        with open('src/tasks/share_task.py', encoding='utf-8') as f:
            src = f.read()
        run_body = src.split('def run_once')[0]
        self.assertIn('range(SHARE_RETRY + 1)', run_body, '没有按 SHARE_RETRY 重试')
        self.assertIn('back_to_main(', run_body, '重试前没有退回主页面')
        self.assertIn('should_stop(', run_body, '没有响应停止')

        once = src.split('def run_once')[1].split('def finish_share')[0]
        # 分享入口只点一次（不在循环里）
        entry_pos = once.index('click_relative(*SHARE_ENTRY_REL)')
        loop_pos = once.index('range(1, PERSONAL_SHARE_CLICKS + 1)')
        self.assertLess(entry_pos, loop_pos, '分享入口必须在 personal_share 循环之前')
        self.assertNotIn('for', once[:entry_pos], '分享入口不能在循环里点')
        # 循环体里点的是 personal_share、等 1 秒、再查分享渠道（顺序要对）
        body = once[loop_pos:]
        self.assertIn("safe_click_feature('personal_share'", body, '循环里没点 personal_share')
        self.assertIn('PERSONAL_SHARE_WAIT', body, '点完没等 1 秒')
        self.assertIn('click_share_target(', body, '没有检测分享渠道')
        self.assertLess(body.index('PERSONAL_SHARE_WAIT'),
                        body.index('click_share_target('),
                        '必须先等 1 秒再检测分享渠道')
        self.assertIn('finish_share()', body, '点中分享渠道后没有收尾')

    def test_share_target_covers_qq_and_wechat(self):
        """点分享渠道时两个都要查，不能先把 QQ 的超时等满再看微信。"""
        from src.tasks.share_task import SHARE_TARGETS, ShareTask
        self.assertEqual(('share_qq', 'share_wechat'), SHARE_TARGETS)
        with open('src/tasks/share_task.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def click_share_target')[1].split('def finish_share')[0]
        # 循环里遍历所有渠道
        self.assertIn('for name in SHARE_TARGETS', body, '没有遍历所有分享渠道')
        self.assertIn('self.click_box(', body, '没有点击命中的渠道')
        self.assertIn('should_stop(', body, 'click_share_target 没有响应停止')
        # 两个渠道模板都必须真实存在（名字写错会抛 FeatureSet not found）
        coco = _load_json(COCO_PATH)
        names = {c['name'] for c in coco['categories']}
        for target in SHARE_TARGETS:
            self.assertIn(target, names, f'模板 {target} 不存在于标注里')

    def test_guide_scroll_stays_inside_list(self):
        """滑动的起止点必须落在列表范围内。

        这是实测踩过的坑：手指滑出列表区域，手势就不生效
        （表现是"按住往下滑没办法正常滚动"）。现在用的是需求里给定的两条固定线，
        这里直接从标注里算出列表范围来校验它们。
        """
        coco = _load_json(COCO_PATH)
        cats = {c['id']: c['name'] for c in coco['categories']}
        imgs = {i['id']: i for i in coco['images']}
        centers = {}
        for a in coco['annotations']:
            name = cats[a['category_id']]
            if name in ('guide_listtop', 'guide_listbottom'):
                img = imgs[a['image_id']]
                _, y, _, h = a['bbox']
                centers[name] = (y + h / 2) / img['height']

        self.assertIn('guide_listtop', centers, '缺少 guide_listtop 标注，无法判断列表范围')
        self.assertIn('guide_listbottom', centers, '缺少 guide_listbottom 标注')
        top = centers['guide_listtop']
        bottom = centers['guide_listbottom']
        self.assertLess(top, bottom, 'guide_listtop 应该在 guide_listbottom 上面')

        for label, y in (
            ('往下找起点', GUIDE_SCROLL_DOWN_FROM_Y),
            ('往下找终点', GUIDE_SCROLL_DOWN_TO_Y),
            ('往上找起点', GUIDE_SCROLL_UP_FROM_Y),
            ('往上找终点', GUIDE_SCROLL_UP_TO_Y),
        ):
            self.assertGreaterEqual(y, top, f'{label} {y:.3f} 超出了列表上边缘 {top:.3f}')
            self.assertLessEqual(y, bottom, f'{label} {y:.3f} 超出了列表下边缘 {bottom:.3f}')

    def test_guide_entry_uses_ocr(self):
        """五个任务都要用 OCR 文字进指南，模板只作兜底。

        改用 OCR 的原因：列表条目本身就是文字，OCR 认文字比模板匹配直接，
        也不受标注质量影响。模板保留作 fallback（两条路都有更稳）。
        """
        import importlib
        expected = {
            'mission_task': '任务集',
            'ranklist_task': '排行榜',
            'pointrace_task': '积分赛',
            'teamfight_task': '小队突袭',
            'coinorgin_task': '丰饶之间',
        }
        for mod_name, text in expected.items():
            mod = importlib.import_module(f'src.tasks.{mod_name}')
            self.assertEqual(text, getattr(mod, 'GUIDE_TEXT', None),
                             f'{mod_name} 的 OCR 目标文字应为「{text}」')
            with open(f'src/tasks/{mod_name}.py', encoding='utf-8') as f:
                src = f.read()
            self.assertIn('enter_by_mode(GUIDE_TEXT', src,
                          f'{mod_name} 没有用 OCR 文字调 enter_by_mode')
            # 有「奖励」入口的任务才要求传 reward_item_text；
            # 排行榜在每日任务里没有，就不该有它
            if 'REWARD_ITEM_TEXT' in src:
                self.assertIn('reward_item_text=REWARD_ITEM_TEXT', src,
                              f'{mod_name} 没有把「奖励」的识别文字传进去')
            else:
                self.assertNotIn('reward_item_text=', src,
                                 f'{mod_name} 每日任务里没有它，不该传 reward_item_text')
            self.assertIn('item_feature=GUIDE_ITEM', src,
                          f'{mod_name} 没有把模板作为兜底传进去')
        # enter_guide 内部要先用 OCR 找条目，找不到才退回模板
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            gsrc = f.read()
        on_screen = gsrc.split('def find_entry_on_screen')[1].split('def _sweep_entry')[0]
        self.assertLess(on_screen.index('_find_entry_by_ocr('),
                        on_screen.index('_safe_find_one('),
                        'find_entry_on_screen 应该先 OCR，再退回模板')
        self.assertIn('GO_TEXT_PATTERN', gsrc, '「前往」没有 OCR 兜底')

    def test_guide_stops_at_list_bounds(self):
        """列表两端的判据用 OCR 认条目文字（用户指定）。

        OCR 到「装备」      => 已在列表顶部
        OCR 到「忍具锻造」  => 已在列表底部
        模板 guide_listtop / guide_listbottom 只作兜底（那两个标记很小，
        滑过头就露不全、匹配不到）。
        """
        from src.tasks.guide_nav import GUIDE_BOTTOM_TEXT, GUIDE_TOP_TEXT
        self.assertEqual('装备', GUIDE_TOP_TEXT)
        self.assertEqual('忍具锻造', GUIDE_BOTTOM_TEXT)
        self.assertEqual('guide_listtop', GUIDE_LISTTOP)
        self.assertEqual('guide_listbottom', GUIDE_LISTBOTTOM)
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        # 两个判据都要先 OCR、再退回模板
        top_body = src.split('def at_guide_top')[1].split('def at_guide_bottom')[0]
        self.assertIn('_ocr_has(GUIDE_TOP_PATTERN)', top_body)
        self.assertLess(top_body.index('_ocr_has('), top_body.index('_safe_find_one('),
                        'at_guide_top 应该先 OCR 再退回模板')
        bottom_body = src.split('def at_guide_bottom')[1].split('def _warn_if_bounds')[0]
        self.assertIn('_ocr_has(GUIDE_BOTTOM_PATTERN)', bottom_body)
        self.assertLess(bottom_body.index('_ocr_has('), bottom_body.index('_safe_find_one('),
                        'at_guide_bottom 应该先 OCR 再退回模板')

    def test_stop_is_detected_for_both_stop_buttons(self):
        """两个「停止」入口都要能被检测到。

        ok-script 的停止有两条完全不同的路：
          * 任务卡片：TaskCard.stop_clicked() -> task.disable() + unpause()
                     只置 _enabled=False，不动 exit_event
          * 设备/截图页：executor.stop() -> exit_event.set()
        只查 exit_is_set() 会漏掉任务栏那个 —— 那正是「在一键日常那栏点了停止
        却还在继续操作」的原因。
        """
        from src.tasks.page_nav import _task_disabled
        with open('src/tasks/page_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def stop_requested')[1].split('def should_stop')[0]
        self.assertIn('exit_is_set()', body, '没有检查 executor 级别的停止')
        self.assertIn('_task_disabled', body, '没有检查任务被 disable 的情况')

        class _T:
            def __init__(self, enabled):
                self.enabled = enabled

        self.assertFalse(_task_disabled(_T(True)))
        self.assertTrue(_task_disabled(_T(False)))

    def test_subtask_does_not_mistake_its_own_disabled_for_stop(self):
        """子任务不能因为自己 _enabled=False 就被当成"已停止"。

        一键日常是直接调子任务 run() 的，子任务实例通常从未被单独启用过，
        _enabled 一直是 False。无脑把 False 当停止信号的话，
        子任务会一上来就判定"已停止"、什么都不做。
        """
        with open('src/tasks/page_nav.py', encoding='utf-8') as f:
            body = f.read().split('def stop_requested')[1].split('def should_stop')[0]
        self.assertIn('_parent_task', body, '子任务没有走父任务判断')
        self.assertIn('_saw_enabled', body, '缺少 _saw_enabled 兜底')

    def test_daily_checks_stop_and_registers_parent(self):
        """一键日常每轮查停止；并把父任务登记给子任务。"""
        with open('src/tasks/daily_task.py', encoding='utf-8') as f:
            src = f.read()
        run_body = src.split('def run_sub_task')[0]
        self.assertIn('should_stop(', run_body, '一键日常没有检查停止')
        self.assertIn('_parent_task = self', src,
                      '没有把父任务登记给子任务，子任务无法感知停止')
        # 停止后不应该再去做收尾的"回到主页面"（用户已经要停了，别再操作游戏）
        self.assertIn('已停止', run_body)

    def test_long_loops_check_stop(self):
        """耗时最长的几个循环必须查停止，否则点了停止要等很久才停。"""
        for rel, where in (
            ('src/tasks/coinorgin_task.py', '战斗循环'),
            ('src/tasks/guide_nav.py', '指南滑动'),
            ('src/tasks/mission_task.py', '任务集会所接取'),
            ('src/tasks/pointrace_task.py', '积分赛挑战'),
            ('src/tasks/team_praytask.py', '组织祈福领奖'),
        ):
            with open(rel, encoding='utf-8') as f:
                src = f.read()
            self.assertIn(f"should_stop('{where}')", src,
                          f'{rel} 的{where}没有检查停止')

    def test_guide_detects_no_movement(self):
        """「画面没动」的检测在 _sweep_entry 里，两个方向共用；且要配合模板判据。"""
        from src.tasks.guide_nav import GuideNavTask
        self.assertTrue(callable(getattr(GuideNavTask, 'list_thumb', None)))
        self.assertTrue(callable(getattr(GuideNavTask, 'list_moved', None)))
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        sweep = src.split('def _sweep_entry')[1].split('def click_below')[0]
        self.assertIn('list_moved(', sweep, '_sweep_entry 里没有"画面没动"的检测')
        self.assertIn('to_bottom', sweep, '_sweep_entry 没有按方向区分')
        find_body = src.split('def find_entry_in_guide')[1].split('def find_entry_on_screen')[0]
        self.assertEqual(2, find_body.count('self._sweep_entry('),
                         'find_entry_in_guide 应该对两个方向各调一次 _sweep_entry')

    def test_guide_scroll_interval_is_one_second(self):
        """每次滑动之间要留足 1 秒。

        列表松手后还会惯性滚一会儿，间隔太短时画面还在动就去做模板匹配，
        会出现「明明画面里已经有要找的模板，却判定成没找到」的假失败
        （实测 0.6 秒时偶发）。这个值同时也是两次滑动之间的间隔。
        """
        from src.tasks.guide_nav import GUIDE_SCROLL_AFTER, GUIDE_SCROLL_SETTLE
        self.assertGreaterEqual(GUIDE_SCROLL_AFTER, 1.0,
                                f'松手后只等 {GUIDE_SCROLL_AFTER}s，太短会漏匹配')
        self.assertGreater(GUIDE_SCROLL_SETTLE, 0, '终点按住时间应为正')
        # gesture() 必须把 after 传下去，不能只写在常量里没人用
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        gesture_body = src.split('def gesture')[1].split('def at_guide_top')[0]
        self.assertIn('after_sleep=after', gesture_body,
                      'gesture() 没有把间隔传给 swipe，常量等于没用')

    def test_guide_boundary_only_uses_templates(self):
        """边界只能由 guide_listtop / guide_listbottom 判定。

        「画面没动」**不算**到达边界 —— 它只说明这一下手势没生效
        （滑到列表外面 / 被动画吃掉）。如果把它当成"到头了"，
        会把明明还能滚的列表判死、漏掉目标。
        正确做法：画面没动又没有边界标志时，判为"滑动出问题"，
        记 error 并重试；连续多次才放弃这个方向。
        """
        from src.tasks.guide_nav import GUIDE_STUCK_TOLERANCE
        self.assertGreaterEqual(GUIDE_STUCK_TOLERANCE, 1)
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        sweep = src.split('def _sweep_entry')[1].split('def click_below')[0]
        # 判定边界时必须看模板
        self.assertIn('at_guide_bottom()', sweep)
        self.assertIn('at_guide_top()', sweep)
        # 画面没动但没边界标志 -> 仍要判为滑动出问题（不能悄悄当成到头）
        self.assertIn('滑动出问题', sweep)
        # 但级别要用 warning，不能是 error —— 实测更常见的原因是
        # "这个方向本来就已经到头"（指南列表不保证一打开就在顶部），
        # 报 ERROR 会让用户以为坏了。用户日志验证过：往下 20/20 没动、
        # 往上 78% 能动，条目最终全部找到，功能其实是好的。
        self.assertIn('log_warning', sweep)
        self.assertNotIn('log_error', sweep,
                         '画面没动多半是到头了，不该报 error（会误导用户）')
        # 不能出现"没动就直接 return/break 说已到头"的写法
        self.assertNotIn('画面没有变化（已到', sweep,
                         '不能把"画面没动"直接当成已到边界')
        # 找遍全程：两个方向都要扫
        find_body = src.split('def find_entry_in_guide')[1].split('def find_entry_on_screen')[0]
        self.assertEqual(2, find_body.count('_sweep_entry('),
                         'find_entry_in_guide 应该对两个方向各调一次 _sweep_entry')

    def test_combat_click_verify_covers_all_buttons(self):
        """战斗点击验证：间隔 6 秒，且包含通灵/密卷。"""
        from src.tasks.debug_combat_click import CLICK_INTERVAL, CLICK_ORDER
        self.assertEqual(6.0, CLICK_INTERVAL)
        for name in ('普攻', '一技能', '二技能', '大招', '替身', '密卷', '通灵'):
            self.assertIn(name, CLICK_ORDER, f'战斗点击验证缺少 {name}')

    def test_share_waits_longer_for_personal_share(self):
        """每日分享等 personal_share 的时间放宽到 15 秒。"""
        import src.tasks.share_task as st
        self.assertEqual(15, st.PERSONAL_SHARE_TIMEOUT)
        self.assertGreater(st.PERSONAL_SHARE_TIMEOUT, 5, '应比原来的 5 秒更长')


class TestNoUndefinedConstants(unittest.TestCase):
    """静态找出「用了但没定义」的全大写常量。

    踩过的坑：team_praytask 里函数体用了 REWARD_GO_TIMEOUT，常量块里却只有
    REWARD_ITEM_TIMEOUT —— import 不报错、编译不报错，**只在一键日常跑到那一步
    才抛 NameError**（用户实测才发现的）。这类错误用 ast 就能查出来。

    做法：把每个任务模块里所有形如 XXX_YYY 的大写名字收集起来，
    凡是在函数体里被读取、但模块全局里没有定义、也不是参数/局部变量的，就报出来。
    """

    UPPER_RE = re.compile(r'^[A-Z][A-Z0-9_]{2,}$')

    def _module_level_names(self, tree):
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    # 注意要用 walk：像 `A, B = 0.05, 0.30` 这种元组赋值，
                    # 目标是 ast.Tuple 而不是 ast.Name，只看 Name 会漏掉
                    # （一开始就是这么误报了 GUIDE_LIST_SIG_* ）
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name):
                            names.add(sub.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    names.add(a.asname or a.name.split('.')[0])
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                names.add(node.name)
        return names

    def _local_names(self, func):
        names = set()
        for a in list(func.args.args) + list(func.args.kwonlyargs) + list(func.args.posonlyargs):
            names.add(a.arg)
        if func.args.vararg:
            names.add(func.args.vararg.arg)
        if func.args.kwarg:
            names.add(func.args.kwarg.arg)
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                names.add(node.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    names.add(a.asname or a.name.split('.')[0])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                names.add(node.name)
            elif isinstance(node, (ast.comprehension,)):
                for t in ast.walk(node.target):
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            elif isinstance(node, ast.arg):
                names.add(node.arg)
        return names

    def test_task_modules_have_no_undefined_constants(self):
        import builtins
        problems = []
        modules = sorted(glob.glob(os.path.join('src', '**', '*.py'), recursive=True))
        self.assertTrue(modules, '没找到任何 src 下的模块')
        for path in modules:
            with open(path, encoding='utf-8') as f:
                src = f.read()
            tree = ast.parse(src, filename=path)
            global_names = self._module_level_names(tree) | set(dir(builtins))
            for func in [n for n in ast.walk(tree)
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                known = global_names | self._local_names(func)
                for node in ast.walk(func):
                    if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load):
                        continue
                    if not self.UPPER_RE.match(node.id):
                        continue          # 只查全大写的常量名
                    if node.id not in known:
                        problems.append(f'{path}:{node.lineno} {func.name}() 用了未定义的常量 {node.id}')
        self.assertEqual([], problems,
                         '有常量被使用但没有定义（运行时才会抛 NameError）:\n  '
                         + '\n  '.join(problems))


class TestWaitClickSafety(unittest.TestCase):
    """wait_click 必须"找不到返回 False"，不能抛异常、更不能自调用。

    踩过的坑：ok-script 的 wait_click_feature 默认 raise_if_not_found=True，
    超时抛 WaitFailedException；而我们代码里到处写的是
    `if not self.wait_click(...)`（意思是找不到当 False）。
    两边假设不一致 —— 组织祈福实测因此被炸掉整个任务
    （新版入口已经直接进祈福界面，却还去等旧的 team_playway，
     等 5 秒拿不到就抛异常）。
    """

    def test_wait_click_wraps_without_raising(self):
        with open('src/tasks/page_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def wait_click(')[1].split('# 内部小工具')[0]
        # 只看真正的代码行，去掉 docstring / 注释（里面为了举例写了 self.wait_click(...)）
        code = '\n'.join(
            ln for ln in body.splitlines()
            if not ln.lstrip().startswith(('#', 'if not self.wait_click(', '``', '"""'))
        )
        self.assertIn('self.wait_click_feature(', code,
                      'wait_click 必须调 ok-script 的 wait_click_feature')
        self.assertIn('raise_if_not_found=False', code,
                      '没有关掉 raise_if_not_found，超时还是会抛异常')
        self.assertNotIn('return bool(self.wait_click(', code,
                         'wait_click 自调用会无限递归')

    def test_all_tasks_using_wait_click_inherit_it(self):
        """凡是用 wait_click 的任务，基类必须真的提供它。"""
        import importlib
        for mod_name, cls_name in (
            ('coin_task', 'CoinTask'), ('friend_task', 'FriendTask'),
            ('test_task', 'TestTask'), ('team_praytask', 'TeamPrayTask'),
            ('teamfight_task', 'TeamFightTask'), ('mission_task', 'MissionTask'),
            ('pointrace_task', 'PointRaceTask'), ('ranklist_task', 'RankListTask'),
        ):
            cls = getattr(importlib.import_module(f'src.tasks.{mod_name}'), cls_name)
            self.assertTrue(callable(getattr(cls, 'wait_click', None)),
                            f'{cls_name} 拿不到 wait_click（基类不是 PageNavTask？）')

    def test_teampray_has_no_legacy_entry_steps(self):
        """组织祈福不能再去走旧入口的中间步骤。

        旧路径是「组织 -> 玩法(team_playway) -> 前往 -> team_coinpray」；
        新路径（每日任务 -> 组织祈福 -> 立刻前往）**已经直接落在祈福界面**，
        所以 team_playway / OCR 点「前往」这两步必须去掉，否则会等不到元素而崩。
        """
        with open('src/tasks/team_praytask.py', encoding='utf-8') as f:
            src = f.read()
        run_body = src.split('def enter_teampray')[0]      # 只看 run()
        self.assertNotIn("wait_click('team_playway'", run_body,
                         'run() 里还在等旧的 team_playway')
        self.assertNotIn('click_leftmost_ocr("前往"', run_body,
                         'run() 里还在点旧入口的「前往」')
        self.assertIn('enter_teampray()', run_body)
        # 现在 click_coinpray 接受模板名（超影会换成 qifu_cy_free）
        self.assertIn('self.click_coinpray(', run_body)


def pathlib_read(path):
    """读文件文本（测试文件不用 pathlib，这里给个薄包装）。"""
    with open(path, encoding='utf-8') as f:
        return f.read()


def _load_json(path):
    """读 json 并**确保关闭文件**。

    原来是 _load_json(...) —— 文件句柄交给 GC，测试跑完会累积一堆
    未关闭的文件；CI 上表现为 ResourceWarning: unclosed file 和
    "gc: N uncollectable objects at shutdown"，最终**解释器关闭阶段静默崩溃**
    （连 unittest 的 "Ran N tests" 都不打印），发布因此被误拦。
    """
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _code_only(src):
    """去掉**注释和文档字符串**后的代码文本。

    这些"不许再出现某某写法"的检查必须只看代码：注释和文档字符串里经常会
    引用旧写法来说明改动原因（比如"原来是 swipe_find('main_adventure', ...)"），
    那是**有价值的说明**，不该被判成违规。
    一开始只去了注释，结果自己的文档字符串又被报了一次 —— 所以这里用 ast
    把 docstring 的行范围也找出来排除掉。
    """
    lines = src.splitlines()
    drop = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            body = getattr(node, 'body', None)
            if not isinstance(body, list) or not body:
                continue
            first = body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                end = getattr(first, 'end_lineno', first.lineno) or first.lineno
                drop.update(range(first.lineno, end + 1))
    out = []
    for i, line in enumerate(lines, 1):
        if i in drop:
            continue
        if line.lstrip().startswith('#'):
            continue
        if '#' in line:
            line = line.split('#', 1)[0]
        out.append(line)
    return '\n'.join(out)


class TestMainPageAndWaitFeature(unittest.TestCase):
    """主页面判据统一用 main_guide；等元素要用 wait_feature（不能只查一次）。"""

    def test_main_page_criterion_is_main_guide(self):
        """判断"是否在主页面"用 main_guide，不再用 main_adventure。

        main_guide 在主页面上的位置/图案更稳定，实测比 main_adventure 可靠。
        这个常量是全局的（is_main_page / back_to_main 都走它），
        所以不允许别处再硬编码 main_adventure。
        """
        from src.tasks.page_nav import MAIN_PAGE_FEATURE
        self.assertEqual('main_guide', MAIN_PAGE_FEATURE)
        offenders = []
        for path in sorted(glob.glob(os.path.join('src', '**', '*.py'), recursive=True)):
            with open(path, encoding='utf-8') as f:
                code = _code_only(f.read())
            for i, line in enumerate(code.splitlines(), 1):
                # 只查"当成模板名用"的写法，也就是**带引号**的 main_adventure
                if re.search(r"""['"]main_adventure['"]""", line):
                    offenders.append(f'{path}:{i}: {line.strip()}')
        self.assertEqual([], offenders,
                         '这些地方还在把 main_adventure 当模板名用:\n  ' + '\n  '.join(offenders))

    def test_wait_feature_waits_instead_of_checking_once(self):
        """小队突袭必须**等** teamfight_teamhelp 出现，不能只查一次。

        踩过的坑：结算点完立刻查一次 teamfight_teamhelp，界面还没切回来就被判成
        "没有 teamfight_teamhelp，无法继续"，于是只打了一场就退出。
        """
        import src.tasks.teamfight_task as tf
        from src.tasks.page_nav import PageNavTask
        self.assertTrue(callable(getattr(PageNavTask, 'wait_feature', None)),
                        'PageNavTask 缺少 wait_feature')
        self.assertGreaterEqual(tf.TEAMHELP_WAIT, 5.0,
                                f'等 teamfight_teamhelp 只给了 {tf.TEAMHELP_WAIT} 秒，太短')
        with open('src/tasks/teamfight_task.py', encoding='utf-8') as f:
            src = f.read()
        run_body = src.split('def claim_rewards')[0]
        # 判断能否继续时必须是 wait_feature（带等待），不能是 _safe_find_one（只查一次）
        self.assertIn("wait_feature('teamfight_teamhelp'", run_body,
                      '没有用 wait_feature 等 teamfight_teamhelp')
        self.assertNotIn("_safe_find_one('teamfight_teamhelp') is None", run_body,
                         '还在用只查一次的方式判断 teamfight_teamhelp')

    def test_wait_feature_returns_none_on_timeout(self):
        """wait_feature 超时要返回 None，不能抛异常。"""
        with open('src/tasks/page_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def wait_feature(')[1].split('def wait_click(')[0]
        self.assertIn('return None', body, 'wait_feature 超时应该返回 None')
        self.assertIn('should_stop(', body, 'wait_feature 没有响应停止')


    def test_adventure_entry_uses_fixed_position(self):
        """点击主界面「冒险」入口用固定坐标 rel(0.909, 0.869)，不再模板匹配。

        位置本来就固定，还去模板匹配 + 横向滑动查找纯属多余；
        而且每个人主页背景不同，模板匹配常失败。
        """
        from src.tasks.page_nav import ADVENTURE_ENTRY_REL, PageNavTask
        self.assertEqual((0.909, 0.869), ADVENTURE_ENTRY_REL)
        self.assertTrue(callable(getattr(PageNavTask, 'click_adventure_entry', None)),
                        'PageNavTask 缺少 click_adventure_entry')
        with open('src/tasks/page_nav.py', encoding='utf-8') as f:
            nav = f.read()
        body = nav.split('def click_adventure_entry')[1].split('def wait_feature')[0]
        # 结构必须是"先检测主页面标志，再点固定坐标"
        self.assertIn('is_main_page()', body,
                      'click_adventure_entry 没有先检测主页面标志')
        self.assertIn('ADVENTURE_ENTRY_REL', body,
                      'click_adventure_entry 没有点固定坐标')
        with open('src/tasks/jingying_task.py', encoding='utf-8') as f:
            src = _code_only(f.read())
        self.assertIn('click_adventure_entry()', src,
                      'jingying 没有走 click_adventure_entry()')
        self.assertNotIn('swipe_find(MAIN_PAGE_FEATURE', src,
                         '还在用模板匹配 + 滑动查找去点冒险入口')
        self.assertNotIn("swipe_find('main_adventure'", src,
                         '还在用模板匹配去点冒险入口')
        # 全项目都不许再用模板匹配点冒险入口（只看代码，注释/docstring 不算）
        offenders = []
        for path in sorted(glob.glob(os.path.join('src', '**', '*.py'), recursive=True)):
            with open(path, encoding='utf-8') as f:
                code = _code_only(f.read())
            if "swipe_find('main_adventure'" in code or 'swipe_find("main_adventure"' in code:
                offenders.append(path)
        self.assertEqual([], offenders,
                         '这些文件还在用模板匹配点冒险入口: ' + ', '.join(offenders))


class TestMuMuCompat(unittest.TestCase):
    """新版 MuMu（15+）的原生 IPC 路径适配。

    背景：ok-script 把 MuMu 12 的目录结构写死了 ——
        <root>/nx_device/12.0/shell/sdk/external_renderer_ipc.dll
        vms/MuMuPlayer-12.0-<id>/configs/customer_config.json
    MuMu 15 实测是 nx_device/15.0/... 和 vms/MuMuPlayer-15.0-0/，DLL 是在的，
    只是"版本号那一段"没适配。补丁靠 glob 去掉对版本号的依赖。
    """

    def test_find_ipc_dlls_matches_mumu15_layout(self):
        """MuMu 15 的两个实际位置都能被找到。"""
        from src.mumu_compat import find_ipc_dlls
        with tempfile.TemporaryDirectory() as root:
            for rel in (r'nx_device\15.0\shell\sdk', r'nx_main\sdk'):
                d = os.path.join(root, rel.replace('\\', os.sep))
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'external_renderer_ipc.dll'), 'wb') as f:
                    f.write(b'MZ')
            found = find_ipc_dlls(root)
            self.assertEqual(2, len(found), f'应找到 2 个 DLL，实际 {found}')
            self.assertTrue(any('15.0' in p for p in found), found)
            self.assertTrue(any('nx_main' in p for p in found), found)

    def test_find_ipc_dlls_works_when_folder_is_deeper_than_root(self):
        """★ 真实场景：MuMu 15 上传进来的 nemu_folder 比安装根深两层。

        ok-script 传的是 base_folder() = dirname(dirname(emulator.path))：
            MuMu 12: <root>\\shell\\MuMuPlayer.exe        -> <root>            ✓
            MuMu 15: <root>\\nx_device\\15.0\\shell\\MuMuNxDevice.exe
                     -> <root>\\nx_device\\15.0          ✗ 深了两层
        所以不能假定它就是安装根 —— 必须逐级往上找。
        """
        from src.mumu_compat import candidate_roots, find_ipc_dlls
        with tempfile.TemporaryDirectory() as root:
            for rel in (r'nx_main\sdk', r'nx_device\15.0\shell\sdk'):
                d = os.path.join(root, rel.replace('\\', os.sep))
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'external_renderer_ipc.dll'), 'wb') as f:
                    f.write(b'MZ')
            deeper = os.path.join(root, 'nx_device', '15.0')
            found = find_ipc_dlls(deeper)
            self.assertEqual(2, len(found),
                             f'从深层目录也要能往上找到 DLL，实际 {found}')
            self.assertTrue(any('nx_main' in p for p in found), found)
            # 逐级往上的候选根要包含安装根
            self.assertIn(os.path.abspath(root), candidate_roots(deeper))

    def test_candidate_roots_handles_drive_root_and_none(self):
        from src.mumu_compat import candidate_roots
        self.assertEqual([], candidate_roots(None))
        self.assertEqual([], candidate_roots(''))
        roots = candidate_roots(r'D:\a\b\c\d\e', max_up=3)
        self.assertEqual([os.path.abspath(r'D:\a\b\c\d\e'),
                          os.path.abspath(r'D:\a\b\c\d'),
                          os.path.abspath(r'D:\a\b\c'),
                          os.path.abspath(r'D:\a\b')], roots)

    def test_no_absolute_drive_path_is_hardcoded(self):
        """不许出现写死的盘符/绝对路径 —— 用户可能装在 C/D/E/F 任意盘。

        路径全部是相对 nemu_folder 及其上级目录拼出来的，所以换盘符不受影响。
        """
        with open('src/mumu_compat.py', encoding='utf-8') as f:
            code = _code_only(f.read())
        for letter in 'CDEF':
            self.assertNotIn("'" + letter + ':', code,
                             f'代码里出现了写死的盘符 {letter}:')
            self.assertNotIn('"' + letter + ':', code,
                             f'代码里出现了写死的盘符 {letter}:')

    def test_connect_patch_retries_with_other_roots(self):
        """connect 失败时换其它候选根重试。

        nemu_connect 期望的是"安装根"，而 ok-script 传的是 base_folder()，
        在 nx 布局（nx_main + nx_device/<版本>）下可能是 <root>，也可能是偏深两层的
        <root>/nx_device/<版本>。层级不对时 DLL 也许照样能找到，但 connect 会失败
        —— 表现就是"原生截图无响应"。这一段是推测性兜底，未实机验证。
        """
        from src.mumu_compat import apply
        apply()
        from ok.capture.adb.nemu_ipc import NemuIpcImpl
        self.assertTrue(getattr(NemuIpcImpl.connect, '_mumu_compat', False),
                        'connect 没打补丁')
        with open('src/mumu_compat.py', encoding='utf-8') as f:
            body = f.read().split('def patched_connect')[1].split(
                'patched_connect._mumu_compat')[0]
        self.assertIn('original_connect(self', body, 'connect 补丁没有先走原逻辑')
        self.assertIn('candidate_roots(', body, 'connect 失败后没有换候选根重试')
        self.assertIn('self.nemu_folder = tried', body,
                      '全部失败后没有把 nemu_folder 复位（会污染后续调用）')

    def test_find_ipc_dlls_matches_mumu12_layout(self):
        """老的 MuMu 12 结构也要能命中（补丁不能把 12 弄坏）。"""
        from src.mumu_compat import find_ipc_dlls
        with tempfile.TemporaryDirectory() as root:
            for rel in (r'nx_device\12.0\shell\sdk', r'shell\sdk'):
                d = os.path.join(root, rel.replace('\\', os.sep))
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'external_renderer_ipc.dll'), 'wb') as f:
                    f.write(b'MZ')
            self.assertEqual(2, len(find_ipc_dlls(root)))

    def test_find_ipc_dlls_does_not_depend_on_version_number(self):
        """版本号换成以后的新版本（比如 16.0）也要能找到 —— 不能再写死。"""
        from src.mumu_compat import find_ipc_dlls
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, 'nx_device', '16.0', 'shell', 'sdk')
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, 'external_renderer_ipc.dll'), 'wb') as f:
                f.write(b'MZ')
            self.assertEqual(1, len(find_ipc_dlls(root)))

    def test_find_ipc_dlls_empty_for_missing_folder(self):
        from src.mumu_compat import find_ipc_dlls
        self.assertEqual([], find_ipc_dlls(None))
        self.assertEqual([], find_ipc_dlls(r'Z:\definitely\not\here'))

    def test_keep_alive_config_globbed_by_version(self):
        """后台保活配置按 vms/MuMuPlayer-*/ 匹配，且优先当前实例。"""
        from src.mumu_compat import find_keep_alive_configs
        with tempfile.TemporaryDirectory() as root:
            for name in ('MuMuPlayer-15.0-0', 'MuMuPlayer-15.0-1'):
                d = os.path.join(root, 'vms', name, 'configs')
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'customer_config.json'), 'w', encoding='utf-8') as f:
                    f.write('{}')
            found = find_keep_alive_configs(root, player_id=1)
            self.assertEqual(2, len(found))
            self.assertTrue(
                found[0].endswith(f'MuMuPlayer-15.0-1{os.sep}configs{os.sep}customer_config.json'),
                f'当前实例应排在最前，实际 {found}')
        self.assertEqual([], find_keep_alive_configs(r'Z:\definitely\not\here'))

    def test_apply_is_idempotent_and_safe(self):
        """apply() 要能重复调用，且不能把启动搞崩。"""
        import src.mumu_compat as mc
        self.assertTrue(mc.apply())
        self.assertTrue(mc.apply())
        self.assertTrue(mc._patched)
        from ok.capture.adb.nemu_ipc import NemuIpcImpl
        self.assertTrue(getattr(NemuIpcImpl.__init__, '_mumu_compat', False))

    def test_patch_preserves_original_behaviour_first(self):
        """补丁必须先走 ok-script 原逻辑 —— MuMu 12 行为不能变。"""
        with open('src/mumu_compat.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def patched_init')[1].split('patched_init._mumu_compat')[0]
        self.assertIn('original_init(self', body, '没有调用原始 init')
        self.assertLess(body.index('original_init(self'), body.index('find_ipc_dlls('),
                        '扩展查找必须在原逻辑失败之后才做')
        self.assertIn('original_error = e', body,
                      'except ... as e 的变量块外会被删除，必须另存（否则 NameError）')

    def test_main_applies_patch_before_start(self):
        """两个入口都要在 ok.start() 之前打补丁。

        注意用 _code_only 去掉注释：main.py 的注释里就写着「必须在 ok.start() 之前」，
        直接 search 会命中注释、把顺序判断搞反（这里已经栽过一次）。
        """
        for rel in ('main.py', 'main_debug.py'):
            with open(rel, encoding='utf-8') as f:
                code = _code_only(f.read())
            self.assertIn('apply_mumu_compat()', code, f'{rel} 没打补丁')
            self.assertIn('ok.start()', code, f'{rel} 里没看到 ok.start()')
            self.assertLess(code.index('apply_mumu_compat()'), code.index('ok.start()'),
                            f'{rel} 里补丁必须在 ok.start() 之前')


class TestGuideAdbSwipeCompensation(unittest.TestCase):
    """纯 adb 路径丢掉 settle_time 的补偿。

    ok-script 的 swipe 第三条路是 ``input swipe x1 y1 x2 y2 <ms>``，
    settle_time 被完全丢弃 —— 我们"拖到终点按住 0.35 秒"的意图退化成一次快速甩动，
    实测这种列表根本不滚（用户反馈：指南里上下滑动失灵，往下找滑不动）。
    打包版没有 uiautomator2，所以 ADB 用户必定走这条路，必须补偿。
    """

    def test_duration_differs_by_path(self):
        from src.tasks.guide_nav import (
            GUIDE_SWIPE_DURATION_ADB,
            GUIDE_SWIPE_DURATION_ADB_SLOW,
            GUIDE_SWIPE_DURATION_IPC,
        )
        self.assertLess(GUIDE_SWIPE_DURATION_IPC, GUIDE_SWIPE_DURATION_ADB,
                        '纯 adb 的拖动时长必须比 IPC 长，否则会被当成甩动')
        self.assertLess(GUIDE_SWIPE_DURATION_ADB, GUIDE_SWIPE_DURATION_ADB_SLOW)

    def test_gesture_uses_path_aware_duration(self):
        from src.tasks.guide_nav import GuideNavTask
        self.assertTrue(callable(getattr(GuideNavTask, 'uses_settle_time', None)))
        self.assertTrue(callable(getattr(GuideNavTask, 'default_swipe_duration', None)))
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('    def gesture')[1].split('def uses_settle_time')[0]
        self.assertIn('duration = self.default_swipe_duration()', body,
                      'gesture 没有按路径取 duration')
        self.assertIn('duration=duration', body, 'gesture 没把 duration 传给 swipe')
        uses = src.split('def uses_settle_time')[1].split('def default_swipe_duration')[0]
        self.assertIn('NemuIpcCaptureMethod', uses, '没有判断原生 IPC')
        self.assertIn('use_u2', uses, '没有判断 uiautomator2')

    def test_sweep_escalates_to_slow_before_giving_up(self):
        """滑不动时先慢速补救，再计入 stuck —— 不能一上来就判失败。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        sweep = src.split('def _sweep_entry')[1].split('def click_below')[0]
        self.assertIn('slow=True', sweep, '没有慢速补救')
        self.assertIn('slow_retry_used', sweep, '慢速补救没有次数控制（会反复拖延）')
        self.assertLess(sweep.index('slow_retry_used'), sweep.rindex('stuck_streak += 1'),
                        '慢速补救必须在 stuck_streak 自增之前')

    def test_scroll_guide_accepts_slow_and_inner(self):
        """scroll_guide 要支持两级补救：慢速拖动 + 内缩起止线。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('def scroll_guide(self, to_bottom=True, slow=False, inner=False)', src)
        self.assertIn('default_swipe_duration(slow=slow)', src)
        # 内缩线要真的被用上
        body = src.split('def scroll_guide')[1].split('def list_thumb')[0]
        self.assertIn('GUIDE_SCROLL_INNER_FROM_Y', body, '内缩线没在 scroll_guide 里用')
        self.assertIn('if inner:', body, '没有区分 inner 模式')

    def test_inner_scroll_lines_are_symmetric_and_inside_list(self):
        """★ 内缩备用线：两个方向的起点都必须落在列表内部。

        这是针对"只有一个方向滑不动"的关键假设：**起点必须落在列表的可触摸区**，
        而用户给的两条线起点分别在 0.777 / 0.325 —— 起点位置本来就不对称，
        往下找的 0.777 有可能压在列表之外（底下还有别的面板）。
        """
        from src.tasks.guide_nav import (
            GUIDE_SCROLL_INNER_FROM_Y,
            GUIDE_SCROLL_INNER_TO_Y,
        )
        self.assertLess(GUIDE_SCROLL_INNER_TO_Y, GUIDE_SCROLL_INNER_FROM_Y)
        # 内缩：比用户给的 0.777 / 0.325 更靠里
        self.assertLess(GUIDE_SCROLL_INNER_FROM_Y, 0.777, '内缩线的起点应该更靠里')
        self.assertGreater(GUIDE_SCROLL_INNER_TO_Y, 0.325, '内缩线的终点应该更靠里')
        # 落在列表范围内（按标注量出来约 0.162 ~ 0.828），且离边缘留有余量
        coco = _load_json(COCO_PATH)
        cats = {c['id']: c['name'] for c in coco['categories']}
        imgs = {i['id']: i for i in coco['images']}
        centers = {}
        for a in coco['annotations']:
            name = cats[a['category_id']]
            if name in ('guide_listtop', 'guide_listbottom'):
                _, y, _, h = a['bbox']
                centers[name] = (y + h / 2) / imgs[a['image_id']]['height']
        top, bottom = centers['guide_listtop'], centers['guide_listbottom']
        for label, value in (('内缩起点', GUIDE_SCROLL_INNER_FROM_Y),
                             ('内缩终点', GUIDE_SCROLL_INNER_TO_Y)):
            self.assertGreater(value, top, f'{label} {value} 超出列表上边缘')
            self.assertLess(value, bottom, f'{label} {value} 超出列表下边缘')

    def test_sweep_has_two_level_remediation(self):
        """_sweep_entry 里两级补救都要有，且都在计入 stuck 之前。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            sweep = f.read().split('def _sweep_entry')[1].split('def click_below')[0]
        self.assertIn('slow_retry_used', sweep, '没有慢速拖动补救')
        self.assertIn('inner_retry_used', sweep, '没有内缩起止线补救')
        self.assertIn('换成另一条起止线', sweep,
                              '滑不动时应该换另一条起止线再试（用户实测有效）')
        self.assertIn('new_inner = not inner_mode', sweep,
                              '换的是**另一条**线，不是固定换成内缩线')
        # 两级补救都必须排在 stuck_streak 自增之前
        last_stuck = sweep.rindex('stuck_streak += 1')
        self.assertLess(sweep.index('slow_retry_used = True'), last_stuck)
        self.assertLess(sweep.index('inner_retry_used = True'), last_stuck)


class TestReleaseNotesHygiene(unittest.TestCase):
    """发布正文的更新日志只该有**面向用户的功能变化**。

    踩过的坑：v0.1.12 的更新日志直接用了 commit 标题列表，混进了两类东西 ——
      * 跟功能无关的：「README 删掉过时的丰饶之间入口条目」「README 措辞」
      * 内部对话内容：「修复...（用户指出的真 bug）」
    这两类给用户看都没意义，第二类更不该外泄。

    现在有两道防线：build.yml 里过滤 + 可选的手写覆盖文件。
    """

    # 内部改动用的前缀约定
    INTERNAL_PREFIX = re.compile(r'^(chore|docs|doc|test|tests|ci|style|build)\s*[:：]')
    INTERNAL_KEYWORD = re.compile(
        r'README|readme|文档|注释|测试|用例|门禁|工作流|workflow|依赖|格式化')
    # 会暴露内部沟通的措辞
    LEAK_WORD = re.compile(r'用户指出|用户反馈|用户反映|用户报告|根据反馈|有人反馈|对话')

    def _keep(self, subject):
        """复刻 build.yml 的过滤逻辑（按分句，两边必须一致）。

        返回过滤后剩下的内容；空字符串表示整条都被剔掉。
        """
        if self.INTERNAL_PREFIX.match(subject):
            return ''
        kept = []
        for clause in re.split(r'[;；]', subject):
            c = clause.strip()
            if not c:
                continue
            if self.LEAK_WORD.search(c) or self.INTERNAL_KEYWORD.search(c):
                continue
            kept.append(c)
        return '; '.join(kept)

    def test_filter_drops_internal_clauses(self):
        """★ 回归：v0.1.12 泄漏的那几条必须被过滤掉。"""
        # 整条都是内部内容的，过滤后应该什么都不剩
        for subject in (
            'chore: 补 README 的疑难解答',
            'docs: 更新说明',
            'test: 新增回归用例',
            'README 措辞',
        ):
            self.assertEqual('', self._keep(subject),
                             f'这条不该出现在更新日志里: {subject}')
        # 混着内部措辞的分句要被剔掉（这句会暴露内部沟通）
        self.assertNotIn('用户指出', self._keep('修复某个路径层级（用户指出的真 bug）'))

    def test_filter_keeps_feature_clauses_of_mixed_commits(self):
        """混合提交里的**功能分句**必须留下（不能整条丢）。

        踩过：一开始整条丢，结果
          "MuMu 15 原生 IPC 路径适配; ADB 滑动补偿; README 补充"
        连功能一起没了。
        """
        mixed = 'MuMu 15 原生 IPC 路径适配; ADB 滑动补偿; README 补充'
        kept = self._keep(mixed)
        self.assertIn('MuMu 15 原生 IPC 路径适配', kept)
        self.assertIn('ADB 滑动补偿', kept)
        self.assertNotIn('README', kept)

        mixed2 = '每日分享: 点分享入口最多3次; README 删掉过时的丰饶之间入口条目'
        kept2 = self._keep(mixed2)
        self.assertIn('每日分享', kept2)
        self.assertNotIn('README', kept2)

    def test_filter_keeps_user_facing_changes(self):
        """真功能变化不能被误杀。"""
        for subject in (
            '每日分享支持微信: 检测 share_qq 或 share_wechat, 点中哪个都算成功',
            '小队突袭流程重构: 打完一场判断能否继续, 最多两场',
            '修复 ADB 截图时指南列表上下滑动失灵的问题',
            'MuMu 15 原生 IPC 路径适配; ADB 滑动补偿',
        ):
            self.assertTrue(self._keep(subject), f'这条应该保留: {subject}')

    def test_workflow_filters_and_supports_override(self):
        """build.yml 里必须真的有过滤（分句 + 泄漏词）+ 手写覆盖这两条路径。"""
        with open('.github/workflows/build.yml', encoding='utf-8') as f:
            wf = f.read()
        self.assertIn('skipPrefix', wf, 'build.yml 没有按前缀过滤')
        self.assertIn('skipKeyword', wf, 'build.yml 没有按关键词过滤')
        self.assertIn('skipLeak', wf, 'build.yml 没有过滤会暴露内部沟通的措辞')
        for kw in ('chore', 'docs', 'test', 'ci'):
            self.assertIn(kw, wf, f'过滤前缀里缺 {kw}')
        self.assertIn("split '[;；]'", wf, 'build.yml 没有按分句过滤（会误杀混合提交）')
        # 不能再直接把原始 CHANGES 塞进正文
        self.assertNotIn('$body += $env:CHANGES.Trim()', wf,
                         '正文还在直接用未过滤的 commit 列表')
        self.assertIn('$changeBlock', wf, '没有用过滤后的内容')
        # 手写覆盖
        self.assertIn('.github/release-notes/', wf, '没有手写更新日志的覆盖路径')
        self.assertIn('Test-Path $notesFile', wf, '没有判断覆盖文件是否存在')

    def test_body_strings_have_no_internal_wording(self):
        """**写进正文的文案**不能有内部措辞。

        注意不能整文件搜：$skipLeak 是黑名单，里面**必须**出现这些词
        （它就是靠这些词做过滤的），整文件搜会自相矛盾。
        所以只看 $body += 那些真正写进 release 正文的行。
        """
        with open('.github/workflows/build.yml', encoding='utf-8') as f:
            lines = f.read().splitlines()
        body_lines = [ln.strip() for ln in lines if ln.strip().startswith('$body +=')]
        self.assertTrue(body_lines, '没找到写正文的行，工作流结构变了？')
        for bad in ('用户指出', '用户反馈', '用户反映', '我错了', '疏忽'):
            hits = [ln for ln in body_lines if bad in ln]
            self.assertEqual([], hits, f'正文文案里出现了内部措辞 {bad}: {hits}')


class TestTaskConfigTypes(unittest.TestCase):
    """每个任务的 config_type 声明必须合法。

    踩过的坑：调试任务里写了 {'type': 'drop_down'} 却忘了 options ——
    ok-script 的 ConfigItemFactory 是 `LabelAndDropDown(desc, the_type['options'], ...)`，
    于是抛 KeyError: 'options'。而任务配置是在**主窗口初始化**时构建的，
    所以这一个字段的问题会让**整个程序启动失败**（用户实测：测试版起不来）。
    """

    # 各 type 必需的键。
    # 只列我有把握的两种 —— 别的 type 写法不止一种，列进来只会误报：
    #   * button: 可以是 {"buttons": [...]}，也可以是 {"text": ..., "callback": ...}
    #     （ok-script 官方示例 MyOneTimeTask 用的就是后者）
    #   * text_edit / line_edit / file_selector / global 等没有必填键
    REQUIRED_KEYS = {
        'drop_down': ('options',),
        'multi_selection': ('options',),
    }
    # 例外写法：ConfigItemFactory 里 drop_down 有两种分支 ——
    #     if isinstance(value, list) and 'options_available' in the_type:
    #         return ModifyListItem(..., options_available=...)
    #     return LabelAndDropDown(config_desc, the_type['options'], ...)
    # 也就是说带 options_available 的那种走 ModifyListItem，**不需要 options**。
    # （第一版没考虑这个分支，把 MyOneTimeTask 里的合法写法误报成错误。）
    ALTERNATIVES = {
        'drop_down': ('options_available',),
    }

    def tearDown(self):
        pass

    def test_config_types_are_valid(self):
        from src.tasks.daily_task import DailyTask
        candidates = [DailyTask]
        problems = []

        # 直接把 config.py 里注册的 onetime 任务全实例化检查太重，
        # 这里改成静态扫源码：找出所有 config_type.update({...}) 里的 type 声明。
        for path in sorted(glob.glob(os.path.join('src', '**', '*.py'), recursive=True)):
            with open(path, encoding='utf-8') as f:
                src = f.read()
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                # 只关心 {"type": "xxx", ...} 这种字面量字典
                if not isinstance(node, ast.Dict):
                    continue
                keys = [k.value for k in node.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                if 'type' not in keys:
                    continue
                type_values = [
                    v.value for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant) and k.value == 'type'
                    and isinstance(v, ast.Constant) and isinstance(v.value, str)
                ]
                for type_value in type_values:
                    required = self.REQUIRED_KEYS.get(type_value)
                    if not required:
                        continue
                    # 有例外写法就放过（见 ALTERNATIVES）
                    if any(alt in keys for alt in self.ALTERNATIVES.get(type_value, ())):
                        continue
                    for req in required:
                        if req not in keys:
                            problems.append(
                                f'{path}:{node.lineno} 声明了 type={type_value!r} '
                                f'但缺少 {req!r} 键（会导致 KeyError，程序启动失败）')
        self.assertEqual([], problems,
                         'config_type 声明不合法:\n  ' + '\n  '.join(problems))

    def test_guide_scroll_task_dropdowns_have_options(self):
        """★ 回归：就是这条让测试版起不来的。"""
        with open('src/tasks/debug_guide_scroll.py', encoding='utf-8') as f:
            src = f.read()
        tree = ast.parse(src)
        found = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            pairs = {k.value: v for k, v in zip(node.keys, node.values)
                     if isinstance(k, ast.Constant)}
            if pairs.get('type') and getattr(pairs['type'], 'value', None) == 'drop_down':
                found += 1
                self.assertIn('options', pairs,
                              f'{src[:0]}debug_guide_scroll 的 drop_down 缺 options')
                opts = pairs['options']
                self.assertIsInstance(opts, ast.Call, 'options 应该是 list(...)')
        self.assertGreaterEqual(found, 2, '至少应有「测试方向」和「起止线」两个下拉框')

    def test_every_registered_task_can_be_configured(self):
        """config.py 里注册的任务类都能 import（避免注册了不存在的类）。"""
        import importlib
        from src.config import config
        pairs = config['onetime_tasks']
        self.assertTrue(pairs)
        for module_name, class_name in pairs:
            mod = importlib.import_module(module_name)
            self.assertTrue(hasattr(mod, class_name),
                            f'{module_name} 里没有 {class_name}')


class TestGuideEntryRegion(unittest.TestCase):
    """指南条目必须在**左侧列表区域内**才算找到。

    踩过的坑（用户日志 2026-10-13 实证）：self.ocr() 是全屏识别，
    而「指南」界面右侧有详情/预览面板，里面也会出现条目名称：
        23:40:18 OCR 认到「积分赛」  (245, 508)    x=0.096  左侧 -> 成功进入
        23:49:54 OCR 认到「丰饶之间」(1805, 744)   x=0.705  右侧 -> 点过去没反应
        23:50:33 ERROR 没能通过指南进入丰饶之间，任务终止
    右侧显示什么由游戏内容决定（活动/进度），所以会"第一天能用、后来突然不行"。
    """

    def test_region_constants(self):
        from src.tasks.guide_nav import (
            GUIDE_LIST_HIT_X_MAX,
            GUIDE_LIST_HIT_Y_MAX,
            GUIDE_LIST_HIT_Y_MIN,
        )
        # x 上限必须能挡住右侧面板（日志里失败那个是 0.705）
        self.assertLess(GUIDE_LIST_HIT_X_MAX, 0.5,
                        'x 上限太大，会放进右侧面板里的同名文字')
        # 但必须放过列表里的条目（日志里成功的是 0.055 ~ 0.096）
        self.assertGreater(GUIDE_LIST_HIT_X_MAX, 0.15)
        self.assertLess(GUIDE_LIST_HIT_Y_MIN, GUIDE_LIST_HIT_Y_MAX)

    def test_real_log_positions_are_classified_correctly(self):
        """★ 回归：拿日志里真实出现过的 5 个坐标验证。"""
        from src.tasks.guide_nav import (
            GUIDE_LIST_HIT_X_MAX,
            GUIDE_LIST_HIT_Y_MAX,
            GUIDE_LIST_HIT_Y_MIN,
        )
        W, H = 2560, 1440      # 用户的分辨率

        def accepted(x, y):
            cx, cy = x / W, y / H
            return (cx <= GUIDE_LIST_HIT_X_MAX
                    and GUIDE_LIST_HIT_Y_MIN <= cy <= GUIDE_LIST_HIT_Y_MAX)

        # 日志里"成功进入"的位置，必须接受
        for x, y in ((245, 508), (147, 707), (141, 701), (243, 630), (192, 831)):
            self.assertTrue(accepted(x, y), f'({x},{y}) 是列表里的条目，不该被拒绝')
        # 日志里"点到右侧导致失败"的位置，必须拒绝
        self.assertFalse(accepted(1805, 744),
                         '(1805,744) 在屏幕右侧，就是它导致"没能通过指南进入"')

    def test_find_entry_filters_by_region(self):
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        # 区域过滤在 _find_entry_by_ocr 里（find_entry_on_screen 调它）
        body = src.split('def _find_entry_by_ocr')[1].split('def find_entry_on_screen')[0]
        self.assertIn('GUIDE_LIST_HIT_X_MAX', body, '没有按 x 区域过滤')
        self.assertIn('GUIDE_LIST_HIT_Y_MIN', body, '没有按 y 区域过滤')
        # 认到但不在区域里时要明确说出来，否则用户只看到"找不到"，无从判断
        self.assertIn('都不在', body, '没有把"认到但位置不对"明确报出来')
        # 整体顺序仍然是"先 OCR 再模板兜底"
        whole = src.split('def find_entry_on_screen')[1].split('def _sweep_entry')[0]
        self.assertLess(whole.index('_find_entry_by_ocr('),
                        whole.index('_safe_find_one('),
                        '应该先 OCR 再退回模板')


class TestEntryModeWiring(unittest.TestCase):
    """「进入方式」选项的接线检查。

    踩过的坑：DailyTask 继承 PageNavTask（不是 GuideNavTask），
    而我一开始在 daily_task 里写了 self.entry_mode() —— 那是 GuideNavTask 的方法，
    一键日常一跑就 AttributeError，整条日常链被中断。
    """

    def test_daily_task_only_uses_what_it_has(self):
        """★ 回归：DailyTask 不能调用 GuideNavTask 才有的方法。"""
        from src.tasks.daily_task import DailyTask
        from src.tasks.guide_nav import ENTRY_MODE_GUIDE, ENTRY_MODE_KEY
        import inspect

        self.assertTrue(hasattr(DailyTask, 'supports_entry_mode'),
                        'DailyTask 要有 supports_entry_mode（判断透传给谁）')
        src = inspect.getsource(DailyTask)
        # 这些方法只在 GuideNavTask 上，DailyTask 用不了
        for forbidden in ('self.entry_mode()', 'self.enter_by_mode('):
            self.assertNotIn(forbidden, src,
                             f'DailyTask 不能调 {forbidden}（那是 GuideNavTask 的方法）')
        # 它应该直接读配置
        self.assertIn('ENTRY_MODE_KEY', src)
        self.assertIn('ENTRY_MODE_GUIDE', src)

    def test_supports_entry_mode_reflects_registration(self):
        """supports_entry_mode 要按"是否真的登记了选项"判断。

        组织祈福也继承 GuideNavTask，但它走自己那套 main_reward 流程、
        没登记这个选项 —— 不能因为继承关系就返回 True。
        """
        import importlib
        expected = {
            ('mission_task', 'MissionTask'): True,
            ('pointrace_task', 'PointRaceTask'): True,
            ('teamfight_task', 'TeamFightTask'): True,
            ('coinorgin_task', 'CoinOrginTask'): True,
            ('ranklist_task', 'RankListTask'): True,      # 登记了，但只有「忍界指引」
            ('team_praytask', 'TeamPrayTask'): False,     # 没登记
            ('daily_task', 'DailyTask'): False,           # 总开关自己不需要
        }
        for (mod_name, cls_name), want in expected.items():
            mod = importlib.import_module(f'src.tasks.{mod_name}')
            getattr(mod, cls_name)          # 类必须存在
            with open(f'src/tasks/{mod_name}.py', encoding='utf-8') as f:
                registered = 'add_entry_mode_config' in f.read()
            # 静态判断"是否登记"应与期望一致
            self.assertEqual(want, registered,
                             f'{cls_name} 的登记状态与期望不符（期望 {want}）')

    def test_ranklist_has_no_reward_option(self):
        """排行榜在每日任务里没有 -> 选项里不能出现「奖励」。"""
        with open('src/tasks/ranklist_task.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('add_entry_mode_config()', src,
                      '排行榜应该登记"只走指南"（不传 reward_item_text）')
        self.assertNotIn('add_entry_mode_config(REWARD_ITEM_TEXT)', src)

    def test_reward_texts_are_the_agreed_ones(self):
        """各任务在每日任务里识别的文字，按需求定死。"""
        expect = {
            'mission_task': '集会所',
            'pointrace_task': '积分赛',
            'teamfight_task': '小队突袭',
            'coinorgin_task': '丰饶',
        }
        for mod_name, text in expect.items():
            with open(f'src/tasks/{mod_name}.py', encoding='utf-8') as f:
                src = f.read()
            self.assertIn(f"REWARD_ITEM_TEXT = '{text}'", src,
                          f'{mod_name} 的奖励识别文字应为「{text}」')


class TestRewardScrollLines(unittest.TestCase):
    """「奖励 → 每日任务」页面的左右滑动用**固定两条线**（用户实测指定）。

    之前的实现是"屏幕中央 + 距离 0.35 算出来的"，用户实测那个位置根本滑不动
    （左右都没反应）。而且左右滑动**必须在点进「每日任务」子页面之后**做 ——
    之前"没反应"很可能就是没真正进到那一层，滑在了奖励主页上。
    """

    def test_fixed_lines_match_the_spec(self):
        from src.tasks.guide_nav import (
            REWARD_SCROLL_LEFT_FROM,
            REWARD_SCROLL_LEFT_TO,
            REWARD_SCROLL_RIGHT_FROM,
            REWARD_SCROLL_RIGHT_TO,
        )
        # 用户给的：往左找 (0.355,0.378) -> (0.808,0.368)
        self.assertEqual((0.355, 0.378), REWARD_SCROLL_LEFT_FROM)
        self.assertEqual((0.808, 0.368), REWARD_SCROLL_LEFT_TO)
        # 往右找是反向
        self.assertEqual((0.808, 0.368), REWARD_SCROLL_RIGHT_FROM)
        self.assertEqual((0.355, 0.378), REWARD_SCROLL_RIGHT_TO)
        # 两条线必须互为反向（否则两个方向会滑到同一处）
        self.assertEqual(REWARD_SCROLL_LEFT_TO, REWARD_SCROLL_RIGHT_FROM)
        self.assertEqual(REWARD_SCROLL_LEFT_FROM, REWARD_SCROLL_RIGHT_TO)
        # 手指方向和内容方向相反：往左找 => 手指往右
        self.assertGreater(REWARD_SCROLL_LEFT_TO[0], REWARD_SCROLL_LEFT_FROM[0],
                           '往左找时手指应该往**右**拖（内容往右，露出左边的内容）')

    def test_scroll_reward_uses_fixed_lines(self):
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def scroll_reward')[1].split('def exit_reward')[0]
        for name in ('REWARD_SCROLL_LEFT_FROM', 'REWARD_SCROLL_LEFT_TO',
                     'REWARD_SCROLL_RIGHT_FROM', 'REWARD_SCROLL_RIGHT_TO'):
            self.assertIn(name, body, f'scroll_reward 没用 {name}')
        # 不该再用"中央 + 距离"那种算法
        self.assertNotIn('REWARD_SCROLL_DISTANCE', src,
                         '旧的"中央+距离"常量应该已经删掉')
        self.assertIn('to_left', body, '参数应按"想看哪边的内容"命名')

    def test_daily_task_click_retries_before_scrolling(self):
        """必须先 OCR 点「每日任务」并成功，才允许开始左右滑。"""
        from src.tasks.guide_nav import REWARD_DAILY_TASK_ATTEMPTS
        self.assertGreaterEqual(REWARD_DAILY_TASK_ATTEMPTS, 2, '点「每日任务」要有重试')
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        enter = src.split('def enter_reward')[1].split('def find_reward_item')[0]
        # 顺序：点「每日任务」在滑动之前
        self.assertIn('DAILY_TASK_PATTERN', enter, '没有 OCR 点「每日任务」')
        self.assertLess(enter.index('DAILY_TASK_PATTERN'), enter.index('find_reward_item'),
                        '必须先进「每日任务」再滑动找条目')
        self.assertIn('REWARD_DAILY_TASK_ATTEMPTS', enter, '没有重试')
        # 点不进去就不能滑
        self.assertIn('return False', enter)


class TestRewardScrollSettle(unittest.TestCase):
    """滑动之后要等画面稳定，再 OCR + 点击。

    用户指出的漏项：横向列表松手后还有惯性滚动，立刻 OCR 拿到的坐标
    在点下去时已经过期 —— 会点错位置。
    """

    def test_settle_delay_is_two_seconds(self):
        from src.tasks.guide_nav import REWARD_SCROLL_AFTER
        self.assertGreaterEqual(REWARD_SCROLL_AFTER, 2.0,
                                '滑动后至少要等 2 秒再点，否则会点错位置')

    def test_every_reward_scroll_is_followed_by_wait(self):
        """每个 scroll_reward 调用后面都必须紧跟等待。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            lines = f.read().splitlines()
        checked = 0
        for i, ln in enumerate(lines):
            if 'self.scroll_reward(' not in ln:
                continue
            checked += 1
            # 允许下一行是注释，再下一行是 sleep
            window = '\n'.join(lines[i + 1:i + 4])
            self.assertIn('REWARD_SCROLL_AFTER', window,
                          f'L{i + 1} 的 scroll_reward 后面没有等画面稳定')
        self.assertGreaterEqual(checked, 2, '应该有两个方向的滑动调用')

    def test_wait_before_clicking_go(self):
        """点「立刻前往」前也要确认稳定（anchor 一动就可能点偏）。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        enter = src.split('def enter_reward')[1].split('def find_reward_item')[0]
        self.assertIn('REWARD_SCROLL_AFTER', enter, '点「立刻前往」前没有等待')
        self.assertLess(enter.index('REWARD_SCROLL_AFTER'), enter.index('click_below'),
                        '等待必须在 click_below 之前')


class TestRewardModeDisabled(unittest.TestCase):
    """「奖励」（每日任务）进入方式已停用 —— 界面上不能还留着这个选项。

    踩过的坑：四个任务走 add_entry_mode_config()（那里停用了），
    但**一键日常的选项是直接写在 config_type 里的**，漏了 ——
    用户看到的界面下拉框里还是有「奖励」。所以这里做全项目扫描：
    只要 REWARD_MODE_ENABLED 是 False，任何地方都不许把它列进 options。
    """

    def test_no_place_lists_reward_as_an_option_when_disabled(self):
        from src.tasks.guide_nav import REWARD_MODE_ENABLED
        if REWARD_MODE_ENABLED:
            self.skipTest('奖励方式当前是启用的，不用检查')
        offenders = []
        for path in sorted(glob.glob(os.path.join('src', '**', '*.py'), recursive=True)):
            src = _code_only(pathlib_read(path))
            for i, line in enumerate(src.splitlines(), 1):
                # 只查真正把它当选项列出来的写法
                # 只查字典里写死的选项列表（options 带引号的那种写法）；
                # options.append(...) 是**合法**的条件追加，不能误报
                if ("'options'" in line or '"options"' in line) and 'ENTRY_MODE_REWARD' in line:
                    offenders.append(f'{path}:{i}: {line.strip()}')
        self.assertEqual([], offenders,
                         '奖励方式已停用，但这些地方还把它列在选项里：\n  '
                         + '\n  '.join(offenders))

    def test_reward_mode_switch_is_the_single_source(self):
        """选项必须由开关控制，不能各写各的。"""
        from src.tasks.guide_nav import REWARD_MODE_ENABLED
        self.assertFalse(REWARD_MODE_ENABLED, '现在应该是停用状态')
        with open('src/tasks/daily_task.py', encoding='utf-8') as f:
            dsrc = f.read()
        self.assertIn('_entry_mode_options', dsrc, '一键日常没有走统一的选项函数')
        self.assertIn('REWARD_MODE_ENABLED', dsrc, '一键日常没有受开关控制')


class TestGuideOpenVerification(unittest.TestCase):
    """点 main_guide 之后必须**确认真的进了指南界面**。

    用户日志实证（2026-10-14 13:41）：报了"已点击 main_guide"，但界面根本没换 ——
    之后所有 OCR 结果都是主页面内容（活动/排行榜/积分赛/奖励/丰饶之间/任务集/
    忍界指引/组织/决斗场…），一堆"往下找"全是在滚动主页面左侧那一列图标，
    永远找不到「小队突袭」。而且日志看起来一切正常，极难排查。
    """

    def test_open_guide_exists_and_verifies(self):
        from src.tasks.guide_nav import (
            GUIDE_ENTRY,
            GUIDE_ENTRY_ATTEMPTS,
            GUIDE_ENTRY_VERIFY_WAIT,
            GuideNavTask,
        )
        self.assertTrue(callable(getattr(GuideNavTask, 'open_guide', None)))
        self.assertGreaterEqual(GUIDE_ENTRY_VERIFY_WAIT, 1.0, '至少等 1 秒再确认')
        self.assertGreaterEqual(GUIDE_ENTRY_ATTEMPTS, 2, '点不开要能重试')

        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def open_guide')[1].split('def enter_guide')[0]
        self.assertIn('GUIDE_ENTRY_VERIFY_WAIT', body, '没有等待就确认')
        self.assertIn('_safe_find_one(GUIDE_ENTRY)', body,
                      '没有用 main_guide 判断"是不是还在主页面"')
        self.assertIn('重试', body)

    def test_enter_guide_goes_through_open_guide(self):
        """enter_guide 不能再自己裸点 main_guide（那样就绕过了确认）。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        enter = src.split('def enter_guide')[1].split('def click_below')[0]
        self.assertIn('open_guide()', enter, 'enter_guide 没走 open_guide')
        self.assertNotIn('click_feature(GUIDE_ENTRY', enter,
                         'enter_guide 还在裸点 GUIDE_ENTRY，绕过了"真进去了吗"的确认')


class TestGuideOcrPrefixFallback(unittest.TestCase):
    """条目识别要有"前缀容错"。

    用户日志实证（2026-10-14 13:55）：OCR 把「小队突袭」认成了「小队突装」
    （袭/装 形近，置信度 0.85），精确匹配的正则判为"没找到" ——
    于是一路滑到列表顶部才放弃，日志只写"滑遍都没找到"，极难定位。
    同样的还有「任务集会所」被截断成「任务集」。
    """

    def test_prefix_len_is_reasonable(self):
        from src.tasks.guide_nav import GUIDE_ENTRY_PREFIX_LEN
        self.assertGreaterEqual(GUIDE_ENTRY_PREFIX_LEN, 2, '太短会误匹配')
        self.assertLessEqual(GUIDE_ENTRY_PREFIX_LEN, 4, '太长起不到容错作用')

    def test_real_log_strings_are_matched(self):
        """★ 回归：拿日志里真实出现过的 OCR 字符串验证。"""
        import re
        from src.tasks.guide_nav import GuideNavTask

        class _T(GuideNavTask):
            def __init__(self):
                pass

        t = _T()
        cases = [
            ('小队突袭', '小队突装'),    # ★ 日志里就是这么认错的
            ('任务集会所', '任务集'),      # ★ 日志里被截断
            ('丰饶之间', '丰饶之问'),
            ('小队突袭', '小队突袭'),      # 正常情况当然也要命中
            ('积分赛', '积分赛'),
        ]
        for item, ocr_text in cases:
            pats = t._entry_patterns(re.compile(item))
            hit = [pp.pattern for pp in pats if re.search(pp, ocr_text)]
            self.assertTrue(hit, f'OCR「{ocr_text}」应该能匹配到条目「{item}」')

    def test_fallback_is_logged(self):
        """用容错匹配时必须说出来（否则又是"日志看不出发生了什么"）。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def find_entry_on_screen')[1].split('def _sweep_entry')[0]
        self.assertIn('容错匹配', body, '容错命中时没有明确日志')
        self.assertIn('log_warning', body)


class TestDailySubTaskGuard(unittest.TestCase):
    """一键日常透传「进入方式」时必须用 getattr 兜底。

    踩过的坑（用户实测 2026-10-14 14:07）：supports_entry_mode 定义在
    PageNavTask 上，我默认所有子任务都继承它 —— 但 **NoodleTask 不是**，
    于是一跑到「领取一乐拉面」就 AttributeError，**整条日常链被中断**。

    教训：跨任务调用能力探测一定要 getattr 兜底，不能假设继承关系。
    """

    def test_entry_mode_transfer_uses_getattr(self):
        with open('src/tasks/daily_task.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def run_sub_task')[1]
        self.assertIn("getattr(task, 'supports_entry_mode'", body,
                      '没有用 getattr 兜底探测')
        self.assertIn('callable(supports)', body, '没有确认可调用')
        self.assertNotIn('if task.supports_entry_mode():', body,
                         '直接调用会在没有该方法的子任务上抛 AttributeError')

    def test_some_task_really_lacks_the_method(self):
        """确认"不是所有子任务都有这个方法"这件事本身（解释了为什么要兜底）。"""
        import importlib
        from src.tasks.noodle_task import NoodleTask
        from src.tasks.mission_task import MissionTask
        self.assertFalse(hasattr(NoodleTask, 'supports_entry_mode'),
                         'NoodleTask 不该有这个属性（它不继承 PageNavTask）')
        self.assertTrue(hasattr(MissionTask, 'supports_entry_mode'),
                        'MissionTask 应该有（走指南的那些任务）')

    def test_dev_compat_suppresses_only_filenotfound(self):
        """开发模式降噪补丁只能压 FileNotFoundError，别的异常要照旧抛。"""
        with open('src/dev_compat.py', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('FileNotFoundError', src)
        self.assertIn('raise', src, '只该压 pyappify 找不到可执行文件那一类')

    def test_dev_compat_is_wired_into_entry_points(self):
        for name in ('main.py', 'main_debug.py'):
            with open(name, encoding='utf-8') as f:
                src = f.read()
            self.assertIn('apply_dev_compat()', src, f'{name} 没接入降噪补丁')
            # 缩进要对（我插错过一次，直接插到第 0 列导致 IndentationError）
            self.assertIn('    apply_dev_compat()', src, f'{name} 里的调用缩进不对')


class TestSetUpdateNoteScript(unittest.TestCase):
    """根治脚本：更新日志必须来自 release-notes 文件。

    partial-sync-repo 没有"自定义更新日志"的输入，只能用提交标题拼 ——
    而启动器更新卡直接显示它，于是 docs:/chore:/(用户指出) 这类内部内容
    会原样给用户看到（v0.1.13 就这么泄漏了两次）。
    scripts/set_update_note.py 负责在同步之后把它换成人工审过的那份文案。
    """

    def _mod(self):
        import importlib.util
        path = 'scripts/set_update_note.py'
        spec = importlib.util.spec_from_file_location('set_update_note', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_reads_the_real_v0_1_13_file(self):
        """★ 用真实的发布说明文件做回归：正好 5 条，且没有内部措辞。"""
        mod = self._mod()
        notes = mod.read_notes(pathlib.Path('.github/release-notes/v0.1.13.md'))
        self.assertEqual(5, len(notes), f'应为 5 条，实际 {notes}')
        for n in notes:
            self.assertFalse(n.startswith(('*', '-', '+')), f'没去掉列表符号: {n}')
            for bad in ('NYTN02', '用户指出', 'docs:', 'chore:', '门禁'):
                self.assertNotIn(bad, n, f'第「{n}」条里有内部措辞 {bad}')

    def test_strips_bullets_and_skips_headings(self):
        mod = self._mod()
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / 'x.md'
            f.write_text('# 标题\n\n* 第一条\n- 第二条\n\n## 小标题\n+ 第三条\n---\n',
                         encoding='utf-8')
            self.assertEqual(['第一条', '第二条', '第三条'], mod.read_notes(f))

    def test_missing_file_is_not_an_error(self):
        """没有对应文件时应安静跳过（不是每个版本都必须写）。"""
        mod = self._mod()
        with tempfile.TemporaryDirectory() as d:
            missing = pathlib.Path(d) / 'nope.md'
            with self.assertRaises(FileNotFoundError):
                mod.read_notes(missing)
            # CLI 路径下应是"跳过 + 返回 0"
            rc = mod.main(['--tag', 'v9.9.9', '--notes', str(missing),
                           '--repo', 'https://example.invalid/x.git'])
            self.assertEqual(0, rc, '缺文件时应返回 0（跳过），不该让发布失败')

    def test_scrubs_credentials_from_output(self):
        """URL 里内嵌的凭据不能出现在任何输出里。"""
        mod = self._mod()
        url = 'https://user:S3CR3T-TOKEN@example.com/a/b.git'
        secrets = mod.credentials_in(url)
        self.assertTrue(secrets)
        text = f'fatal: unable to access {url}'
        scrubbed = mod.scrub(text, secrets)
        self.assertNotIn('S3CR3T-TOKEN', scrubbed)
        self.assertIn('***', scrubbed)
        self.assertEqual('https://example.com/a/b.git', mod.clean_url(url))

    def test_workflow_runs_it_after_sync(self):
        """workflow 里必须真的调用它，且在 Sync Repositories 之后。"""
        with open('.github/workflows/build.yml', encoding='utf-8') as f:
            wf = f.read()
        self.assertIn('scripts/set_update_note.py', wf, 'workflow 没调用根治脚本')
        self.assertLess(wf.index('Sync Repositories'),
                        wf.index('scripts/set_update_note.py'),
                        '必须在同步之后跑（同步会先把脏日志写进去）')
        self.assertIn('release-notes', wf, '没把 release-notes 文件传进去')


class TestGuideStuckTouchCleanup(unittest.TestCase):
    """滑不动时先补一次小拖动 —— 模拟"用户手动滑一下就好了"。

    用户实测(2026-10-14)：滑不动出现后**自己手动滑一下，软件就能继续滑**。
    这说明卡住的是**注入的触摸状态**，不是坐标、也不是列表位置 ——
    同一台机器同一坐标，一次 5/5 全 0、一次首次就成；日志里用户线和
    内缩线都出现过全 0。所以补救顺序要以"清状态"打头。
    """

    def test_constants_are_sane(self):
        from src.tasks.guide_nav import (
            GUIDE_CLEANUP_PX,
            GUIDE_CLEANUP_REL,
            GUIDE_CLEANUP_WAIT,
            GUIDE_LIST_HIT_X_MAX,
        )
        # 起点必须在左侧列表之外 —— 否则可能把条目点开
        self.assertGreater(GUIDE_CLEANUP_REL[0], GUIDE_LIST_HIT_X_MAX,
                           '清状态手势的起点不该落在左侧列表里')
        # 位移要超过触摸阈值，否则会被当成"点击"
        self.assertGreaterEqual(GUIDE_CLEANUP_PX, 20, '位移太小会被当成点击')
        self.assertLessEqual(GUIDE_CLEANUP_WAIT, 1.0, '这一步要便宜')

    def test_remediation_is_the_line_switch_not_cleanup(self):
        """补偿手段现在是"换另一条起止线"。

        cleanup_stuck_touch()（注入小拖动 / ADB input swipe / 点击列表）
        三种都实测无效，已经从流程里去掉；测试任务里那条实验也不再需要。
        """
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src2 = f.read()
        body = src2.split('def _sweep_entry')[1].split('def click_below')[0]
        self.assertNotIn('cleanup_stuck_touch()', body,
                         '三条通道都试过且无效，不该再调用')
        self.assertIn('换成另一条起止线', body, '应该改成换线补救')

    def test_press_coordinate_matches_the_request(self):
        """滑不动时"先在列表上点一下"——坐标是用户指定的 (0.106, 0.458)。

        之前我在这里断言过"不能点击、会误触发"，那是我自己的保守假设；
        用户明确要求改成点击这个位置，所以规矩跟着改：
        现在要守的是"点的是用户指定的那个坐标，而且它确实落在左侧列表区域内"。
        """
        from src.tasks.guide_nav import (
            GUIDE_LIST_HIT_X_MAX,
            GUIDE_LIST_HIT_Y_MAX,
            GUIDE_LIST_HIT_Y_MIN,
            GUIDE_PRESS_REL,
        )
        self.assertEqual((0.106, 0.458), GUIDE_PRESS_REL, '坐标要用用户给的值')
        cx, cy = GUIDE_PRESS_REL
        self.assertLessEqual(cx, GUIDE_LIST_HIT_X_MAX, '应落在左侧列表区域内')
        self.assertTrue(GUIDE_LIST_HIT_Y_MIN <= cy <= GUIDE_LIST_HIT_Y_MAX)

    def test_cleanup_does_both_press_and_gesture(self):
        """先点一下（用户要求），再保留拖动兜底。"""
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            src = f.read()
        body = src.split('def cleanup_stuck_touch')[1].split('def open_guide')[0]
        self.assertIn('GUIDE_PRESS_REL', body, '没有点一下那一步')
        self.assertIn('self.click(', body, '应该点击用户指定的位置')
        self.assertIn('self.gesture(', body, '仍要有拖动兜底')
        self.assertIn('shell(', body, '仍要有 ADB 通道兜底')
        # 点完要重置画面，否则下一步拿的是点击前的旧帧
        self.assertIn('reset_scene()', body, '点完要 reset_scene 让画面刷新')


class TestGuideTasksShareOneSweep(unittest.TestCase):
    """所有"在指南里滑动"的任务必须走同一条 _sweep_entry。

    这样"滑不动就换另一条起止线"的修复才能**一处改动覆盖全部任务**；
    如果哪个任务自己写了一套滑动，它就会漏掉这个修复（而且很难发现）。
    """

    GUIDE_TASKS = ('mission_task', 'pointrace_task', 'ranklist_task',
                   'teamfight_task', 'coinorgin_task')

    def test_all_guide_tasks_use_the_shared_entry(self):
        import importlib
        for name in self.GUIDE_TASKS:
            mod = importlib.import_module(f'src.tasks.{name}')
            path = f'src/tasks/{name}.py'
            with open(path, encoding='utf-8') as f:
                src = f.read()
            self.assertIn('enter_by_mode(', src,
                          f'{name} 没走共享的 enter_by_mode')
            # 不许自己写滑动手势（那样会绕过换线修复）
            self.assertNotIn('scroll_guide(', src,
                             f'{name} 自己调了 scroll_guide —— 会绕过 _sweep_entry'
                             f' 里的换线修复')
            self.assertNotIn('gesture(', src,
                             f'{name} 自己写了手势 —— 应该交给 _sweep_entry')

    def test_switch_lives_in_the_shared_sweep(self):
        with open('src/tasks/guide_nav.py', encoding='utf-8') as f:
            g = f.read()
        sweep = g.split('def _sweep_entry')[1].split('def click_below')[0]
        self.assertIn('换成另一条起止线', sweep, '换线修复不在共享路径里')
        self.assertIn('inner_mode = new_inner', sweep, '换线后没有固定用新线')

    def test_reward_entry_task_not_affected(self):
        """组织祈福走的是「奖励 -> 每日任务」，不经过指南滑动。"""
        with open('src/tasks/team_praytask.py', encoding='utf-8') as f:
            src = f.read()
        self.assertNotIn('enter_by_mode', src,
                         '组织祈福不该走指南入口（它走 main_reward）')


class TestMissionEntryText(unittest.TestCase):
    """任务集会所的识别文字必须是「任务集」，不能退化成「任务」。

    自动推导的容错前缀是 2 个字（GUIDE_ENTRY_PREFIX_LEN=2）：
    "任务集会所" -> "任务"，而指南界面上本来就有一处独立显示的「任务」标签，
    可能误匹配到它。所以改成"任务集" + 显式指定容错前缀。
    """

    def test_text_and_prefix(self):
        from src.tasks.mission_task import GUIDE_PREFIX_TEXT, GUIDE_TEXT
        self.assertEqual('任务集', GUIDE_TEXT)
        self.assertEqual('任务集', GUIDE_PREFIX_TEXT)

    def test_patterns_do_not_include_bare_renwu(self):
        import re
        from src.tasks.mission_task import GUIDE_TEXT, MissionTask
        F = type('F', (MissionTask,), {'__module__': 'src.tasks.mission_task',
                                       '__init__': lambda self: None})
        pats = [p.pattern for p in F()._entry_patterns(re.compile(GUIDE_TEXT))]
        self.assertNotIn('任务', pats, '不能退化成 2 字的「任务」')
        # 完整名字和被截断的形式都还要能命中
        for ocr in ('任务集会所', '任务集'):
            self.assertTrue(any(re.search(p, ocr) for p in pats),
                            f'OCR「{ocr}」应该能命中')

    def test_other_tasks_keep_auto_prefix(self):
        """其它任务仍用自动推导的 2 字前缀（行为不变）。"""
        import re
        from src.tasks.teamfight_task import TeamFightTask
        F = type('F', (TeamFightTask,), {'__module__': 'src.tasks.teamfight_task',
                                         '__init__': lambda self: None})
        pats = [p.pattern for p in F()._entry_patterns(re.compile('小队突袭'))]
        self.assertEqual(['小队突袭', '小队'], pats)


class TestNoStrayUnaryPlus(unittest.TestCase):
    """src 下不许出现以 ``+ '字符串'`` 开头的独立语句。

    这种写法**语法合法**，所以 py_compile、import 都不会报错；
    但它等价于 ``+'字符串'``，运行时抛
    ``TypeError: bad operand type for unary +: 'str'`` ——
    2026-11-07 的启动超时日志里就是这么炸的：
    本该提示"关闭应用保活"，结果抛出这个 TypeError，
    用户只看到一句看不懂的报错。
    """

    def test_no_line_starts_with_unary_plus_string(self):
        import re
        bad = []
        for path in sorted(pathlib.Path('src').rglob('*.py')):
            with open(path, encoding='utf-8') as f:
                for no, line in enumerate(f, 1):
                    if re.match(r"\s*\+\s*[\"']", line):
                        bad.append(f'{path}:{no}: {line.strip()[:60]}')
        self.assertEqual([], bad, '出现独立的 unary plus 字符串：\n' + '\n'.join(bad))


class TestSafeClickFeatureOnlyInShare(unittest.TestCase):
    """safe_click_feature 只在 share_task 里定义，别的任务不许用。

    它不是基类方法。2026-12-05 的任务集会所就是调用它崩的：
        AttributeError: 'MissionTask' object has no attribute 'safe_click_feature'
    丰饶之间也犯了同样的错（同一批改动里）。
    """

    def test_safe_click_feature_only_where_defined(self):
        """用了 self.safe_click_feature 的模块，必须自己定义它。

        它**不是**基类方法 —— 每个任务各自实现了一份（gacha / jingying /
        noodle / qiandao / reward / share / teamfight / coinorgin 都有）。
        mission_task 没有却用了，于是任务集会所崩在
        AttributeError: 'MissionTask' object has no attribute 'safe_click_feature'。
        """
        bad = []
        for path in sorted(pathlib.Path('src/tasks').glob('*.py')):
            with open(path, encoding='utf-8') as f:
                src = f.read()
            if 'self.safe_click_feature' not in src:
                continue
            if 'def safe_click_feature' in src:
                continue
            bad.append(path.name)
        self.assertEqual([], bad,
                         '这些模块用了 safe_click_feature 却没自己定义：\n'
                         + '\n'.join(bad))


class TestConfigTypesAreValid(unittest.TestCase):
    """config_type 里声明的 type 必须是 ok-script 认得的类型。

    合法值: drop_down / multi_selection / global / text_edit /
            line_edit / file_selector / button
    数字/布尔/字符串不用写 type，交给默认值自动推断。

    2026-12-05 我写了 {'type': 'int'}，程序启动时直接崩：
        Exception: Unknown config type
    （MainWindow -> OneTimeTaskTab -> ConfigCard -> config_widget）
    整程序打不开，比任务跑不起来严重得多。
    """

    VALID = {'drop_down', 'multi_selection', 'global', 'text_edit',
             'line_edit', 'file_selector', 'button'}

    def test_all_declared_types_are_known(self):
        import re
        bad = []
        for path in sorted(pathlib.Path('src/tasks').glob('*.py')):
            with open(path, encoding='utf-8') as f:
                src = f.read()
            for m in re.finditer(r"'type'\s*:\s*'([a-z_]+)'", src):
                t = m.group(1)
                if t not in self.VALID:
                    line = src[:m.start()].count('\n') + 1
                    bad.append(f'{path.name}:{line} type={t!r}')
        self.assertEqual([], bad,
                         '这些 config_type 用了 ok-script 不认的类型（会导致启动崩溃）：\n'
                         + '\n'.join(bad))


if __name__ == '__main__':
    unittest.main()
