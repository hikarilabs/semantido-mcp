from pydantic import BaseModel, Field


class Plan(BaseModel):
    """The steps still needed to answer the user's latest message."""

    steps: list[str] = Field(
        default_factory=list,
        description=(
            "Remaining steps in order, each one self-contained instruction for an executor "
            "with tools. Empty when the conversation and step results already answer the user."
        ),
    )
