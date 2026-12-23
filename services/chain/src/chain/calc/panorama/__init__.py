"""全景图数据：K 线聚合、四层足迹、时间泳道（规格第 8 节），全部是纯函数。"""

from chain.calc.panorama.block import build_panorama_block
from chain.calc.panorama.types import PanoramaInputs

__all__ = ["PanoramaInputs", "build_panorama_block"]
