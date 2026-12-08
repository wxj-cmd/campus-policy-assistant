"""意图识别子包：预处理 / 规则 / 越界判定 / 分级决策 / 输出约束。

拆分依据是"改动原因不同"：规则内容由教务老师改（外置 JSON），阈值由实验调
（config），判定逻辑由工程改（本包），编排由 app 决定。放在一个 500 行的类里时，
这四类改动会互相踩。

对外只暴露 ``QueryProcessor`` 用到的五个符号，其余内部实现可自由重构。
"""
from backend.services.intent.classifier import IntentClassifier, IntentDecision
from backend.services.intent.out_of_scope import OutOfScopeDetector, ScopeVerdict
from backend.services.intent.preprocess import InputPreprocessor
from backend.services.intent.rules import RuleEngine

__all__ = [
    "InputPreprocessor",
    "RuleEngine",
    "OutOfScopeDetector",
    "ScopeVerdict",
    "IntentClassifier",
    "IntentDecision",
]
