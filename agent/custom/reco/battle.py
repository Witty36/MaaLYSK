from time import monotonic

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_recognition import CustomRecognition


def battle_mode(image):
    """短边 720，取右上角两个倾斜按钮的内部区域，避开描边和分隔线。"""
    if image is None or image.shape[0] != 720 or image.shape[1] < 1000:
        return None
    auto = image[27:49, -180:-142, :3]
    manual = image[20:42, -128:-90, :3]
    # 中位数抑制白字和特效干扰。亮度接近时不切换。
    delta = float(np.median(auto)) - float(np.median(manual))
    if abs(delta) < 25:
        return None
    return "自动" if delta > 0 else "手动"


@AgentServer.custom_recognition("BattleLandscape")
class BattleLandscape(CustomRecognition):
    """竖屏关卡详情也有「空间波动」字样，不能点击战斗说明的关闭位置。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if argv.image is None or argv.image.shape[1] <= argv.image.shape[0]:
            return None
        return self.AnalyzeResult(box=[0, 0, 1, 1], detail={})


@AgentServer.custom_recognition("BattleManual")
class BattleManual(CustomRecognition):
    """由 Pipeline 同时核对战斗按钮文字，命中框指向自动按钮。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if battle_mode(argv.image) != "手动":
            return None
        return self.AnalyzeResult(box=[argv.image.shape[1] - 172, 30, 22, 12], detail={})


@AgentServer.custom_recognition("BattleTimeout")
class BattleTimeout(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        timer = context.get_node_data(argv.node_name)["attach"]
        if monotonic() - timer["开始时间"] >= timer["超时秒数"]:
            return self.AnalyzeResult(box=[0, 0, 1, 1], detail={})
        return None
