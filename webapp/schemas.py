# webapp/schemas.py

from pydantic import BaseModel


class StartRunRequest(BaseModel):
    query: str


class SubmitInputsRequest(BaseModel):
    input_values: dict
