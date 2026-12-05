"""「超影服务」相关：选项登记 + 读取。

有超影服务时，丰饶之间 / 组织祈福 / 任务集会所 / 小队突袭 的流程可以简化，
所以这几个任务（以及「一键日常」）都要有一个"有没有超影服务"的开关。

流程差异还没做，先只把这个开关接上：任务里用 ``has_super_shadow(self)``
判断即可，后续再按分支写各自的简化流程。
"""

SUPER_SHADOW_KEY = '是否有超影服务'
SUPER_SHADOW_NO = '没有'
SUPER_SHADOW_YES = '有'
SUPER_SHADOW_OPTIONS = (SUPER_SHADOW_NO, SUPER_SHADOW_YES)


def add_super_shadow_config(task, default=SUPER_SHADOW_NO):
    """给任务登记「是否有超影服务」选项（默认「没有」，走完整流程）。"""
    task.default_config[SUPER_SHADOW_KEY] = default
    task.config_type[SUPER_SHADOW_KEY] = {
        'type': 'drop_down',
        'options': list(SUPER_SHADOW_OPTIONS),
    }
    task.config_description[SUPER_SHADOW_KEY] = (
        f'{SUPER_SHADOW_YES}：账号有超影服务，部分任务可以走更省事的流程；'
        f'{SUPER_SHADOW_NO}：走完整流程（不确定就选这个）'
    )


def has_super_shadow(task):
    """任务是否勾了「有超影服务」。"""
    return task.config.get(SUPER_SHADOW_KEY, SUPER_SHADOW_NO) == SUPER_SHADOW_YES
