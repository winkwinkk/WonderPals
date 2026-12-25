from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveInt

AgentId = Literal["mischief", "clever", "role_model"]
Policy = Literal["dynamic", "round_robin"]
Action = Literal["CHALLENGE", "EXPLAIN", "HINT", "VERIFY", "CORRECT", "REVISE"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)


class Versioned(Contract):
    version: PositiveInt
