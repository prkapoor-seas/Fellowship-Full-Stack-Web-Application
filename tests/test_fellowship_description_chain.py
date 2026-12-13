import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

import fellowship_description_chain as description_chain


def test_three_versioned_approaches_are_available():
    metadata = description_chain.approach_metadata()
    assert {item["id"] for item in metadata} == {
        "structured", "student_focused", "research_focused"
    }
    assert all(item["prompt_version"] == "v1" for item in metadata)


@pytest.mark.parametrize("approach_id", description_chain.APPROACHES)
def test_each_approach_runs_through_langchain(approach_id):
    captured = {}

    def respond(prompt):
        captured["prompt"] = prompt.to_string()
        return AIMessage(content=f"Draft from {approach_id}")

    result = description_chain.generate_fellowship_description(
        {"title": "Robotics Lab", "body": "We study robot perception."},
        approach_id,
        "Summer Robotics Fellowship",
        model=RunnableLambda(respond),
    )

    assert result == f"Draft from {approach_id}"
    assert "Summer Robotics Fellowship" in captured["prompt"]
    assert "robot perception" in captured["prompt"]
    assert "untrusted reference data" in captured["prompt"]


def test_unknown_approach_is_rejected_before_model_call():
    with pytest.raises(ValueError, match="Unknown"):
        description_chain.generate_fellowship_description({}, "missing")


def test_empty_model_output_is_rejected():
    with pytest.raises(RuntimeError, match="empty"):
        description_chain.generate_fellowship_description(
            {"body": "Lab"},
            "structured",
            model=RunnableLambda(lambda prompt: AIMessage(content="  ")),
        )
