import fellowship
from resume_insights_chain import (
    FacultyInsights,
    FellowshipRecommendation,
    ResumeEvidence,
    ResumeProfile,
    StudentRecommendations,
)


class FakeFellowship:
    def get_fellowship_name(self):
        return "Robotics Fellowship"

    def get_lab_name(self):
        return "Robotics Lab"

    def get_description(self):
        return "Develop and evaluate robot perception systems."

    def get_class_years(self):
        return "Junior, Senior"

    def get_lab_website(self):
        return "https://example.com"


def test_faculty_insights_schema_serializes_for_existing_ui():
    insights = FacultyInsights(
        executive_summary="Relevant robotics evidence is present.",
        strongest_matches=[
            ResumeEvidence(
                qualification="Robotics research",
                evidence="Built a perception pipeline.",
            )
        ],
        relevant_skills=["Python", "Computer vision"],
        research_alignment=[],
        gaps_or_unknowns=["No evaluation metrics are listed."],
        suggested_interview_questions=["How was the pipeline evaluated?"],
        fit_summary="Moderate evidence: relevant work is documented.",
    )

    payload = insights.model_dump()
    assert payload["strongest_matches"][0]["qualification"] == "Robotics research"
    assert set(payload) == {
        "executive_summary",
        "strongest_matches",
        "relevant_skills",
        "research_alignment",
        "gaps_or_unknowns",
        "suggested_interview_questions",
        "fit_summary",
    }


def test_generate_student_profile_delegates_to_langchain_pipeline(monkeypatch):
    captured = {}

    def fake_generate(parsed_resume, fellowship_context):
        captured["resume"] = parsed_resume
        captured["fellowship"] = fellowship_context
        return {"executive_summary": "Structured result"}

    monkeypatch.setattr(fellowship, "generate_faculty_insights", fake_generate)
    result = fellowship.generate_student_profile(
        {"text": "Résumé text", "links": []},
        FakeFellowship(),
    )

    assert result == {"executive_summary": "Structured result"}
    assert captured["fellowship"]["position_title"] == "Robotics Fellowship"
    assert captured["resume"]["text"] == "Résumé text"


def test_resume_profile_defaults_missing_sections_to_empty_lists():
    profile = ResumeProfile()
    assert profile.projects == []
    assert profile.technical_skills == []


def test_student_recommendations_use_fellowship_ids_and_rationales():
    result = StudentRecommendations(
        summary="Two opportunities align with documented robotics work.",
        recommendations=[
            FellowshipRecommendation(
                fellowship_id=10,
                rationale="The project uses relevant perception methods.",
                matching_evidence=["Built a computer-vision pipeline."],
                gaps_or_unknowns=["No ROS experience is listed."],
            )
        ],
    ).model_dump()

    assert result["recommendations"][0]["fellowship_id"] == 10
    assert "perception" in result["recommendations"][0]["rationale"]


def test_class_year_filter_supports_labels_and_legacy_years():
    fellowship = FakeFellowship()
    fellowship.get_class_years = lambda: "Junior, Senior"

    assert fellowship_module_year_eligible(fellowship, "Senior") is True
    assert fellowship_module_year_eligible(fellowship, "2026") is True
    assert fellowship_module_year_eligible(fellowship, "Freshman") is False


def fellowship_module_year_eligible(fellowship_record, class_year):
    return fellowship._is_class_year_eligible(fellowship_record, class_year)
