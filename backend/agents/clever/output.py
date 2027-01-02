"""Bounded JSON decoding shared by clever's independent and group paths."""
import json
import re
from collections.abc import Mapping

from pydantic import Field
from backend.shared.common import Contract


class CleverOutputError(ValueError):
    def __init__(self, stage, *, retryable=False):
        self.stage, self.retryable = stage, retryable
        super().__init__(stage)


class Teaching(Contract):
    explanation: str = Field(max_length=4000)
    self_check: str | None = Field(default=None, max_length=1000)


RETRY_FORMAT = ('上次未通过格式校验，请重新生成一个简短 JSON 对象。'
    '字段仅有 explanation 和可选 self_check。正文引用词语使用中文「」；不要在字符串内使用未转义的英文双引号。'
    '不要输出代码围栏、额外文字或未核对的尝试步骤，不要填写数学字段或依据编号。')


def teaching_instructions(*, hint=False):
    sample = json.dumps({"explanation": "先看计数单位，再按相同单位理解数量。",
                         "self_check": "你能说明每一位表示什么吗？"}, ensure_ascii=False)
    return ("只输出一个 JSON 对象，唯一必填字段 explanation，可选字段 self_check。"
        "explanation 用两到四句简短中文，建议不超过三百字；只保留核对正确的教学步骤。"
        "正文引用词语使用中文「」，不要在 JSON 字符串内部使用未转义的英文双引号。"
        "不要输出 Markdown 围栏、额外字段、尝试性计算或改口文字。"
        "self_check 是留给学生的一个问题，不是模型自己的检查结论；不需要提问时省略。"
        + ("本次是 HINT，必须提供 self_check，只提示方法，不揭示原题答案。" if hint else
           "本次是 EXPLAIN，可以明确说明原题答案及其依据。")
        + "\n输出格式示例（只借用结构，不照抄内容）：" + sample
        + "\nJSON schema：" + json.dumps(Teaching.model_json_schema(), ensure_ascii=False))


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("non-finite JSON")


def decode(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise CleverOutputError("empty_response", retryable=True)
    if len(raw) > 24000:
        raise CleverOutputError("output_too_large")
    text = raw.strip()
    fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text, re.S | re.I)
    if fence:
        text = fence[1].strip()
    try:
        data = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise CleverOutputError("json_format", retryable=True) from None
    if not isinstance(data, dict):
        raise CleverOutputError("json_object", retryable=True)
    return data


def response_text(response):
    if not isinstance(response, Mapping):
        raise CleverOutputError("response_envelope", retryable=True)
    if response.get("finish_reason") not in (None, "completed"):
        raise CleverOutputError("incomplete_response", retryable=True)
    return response.get("final_response")


def render_teaching(data, *, mode="explain"):
    """Teaching fields never become evidence or trusted numeric fields."""
    from .schemas import ExplanationCard, ExplanationStep
    from pydantic import ValidationError
    try:
        teaching = Teaching.model_validate(data, strict=True)
        return ExplanationCard(mode=mode, topic="数学思考",
            steps=[ExplanationStep(explanation=teaching.explanation, question=None)], example=None,
            final_answer=None, next_question=teaching.self_check, references=[], pending_checks=[],
            collaboration_request=None)
    except ValidationError:
        raise CleverOutputError("teaching_schema", retryable=True) from None
