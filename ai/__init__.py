# ai/__init__.py
"""
AI Structured Output Schemas – Architecture Document Section 4.2.

These Pydantic models define the hard validation boundaries for Gemini responses.
They are used both as JSON Schema (sent to Gemini via response_json_schema)
and as runtime validators (model_validate_json on the response).

The evaluation output is a BINARY MATCH FLAG (is_match) driven by the
freelancer profile features embedded in the prompt.

Engineering principle: "Structured data over free text."
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class JobEvaluation(BaseModel):
    """
    Gemini evaluation of a job posting against the user profile.

    The primary output is ``is_match`` — a binary flag indicating whether
    the job is a strong enough fit to warrant a proposal draft.  The LLM
    makes this decision based on the profile features provided in the prompt.
    """

    is_match: bool = Field(
        description=(
            "Binary decision: true if this job is a strong fit for the "
            "freelancer profile and warrants a proposal, false otherwise."
        ),
    )
    reasoning: str = Field(
        description=(
            "Clear, concise explanation of why this job matched or didn't. "
            "Must reference specific skills, budget, or client signals "
            "from the profile and job posting."
        ),
    )
    matched_skills: list[str] = Field(
        default_factory=list,
        description="Skills from the job posting that overlap with the user profile.",
    )
    missing_skills: list[str] = Field(
        default_factory=list,
        description="Skills the job requires that the user profile lacks.",
    )
    suggested_rate: float = Field(
        ge=0,
        description="Recommended bid rate (hourly or fixed) based on job budget and profile rate.",
    )


class ProposalDraft(BaseModel):
    """AI-generated proposal draft for a matched job."""

    cover_letter: str = Field(
        description=(
            "Detailed, technically specific proposal (200-500 words). "
            "Uses MODE A (question-response) when the job has specific questions, "
            "or MODE B (capability showcase) for general postings. "
            "Must include phased timeline, honest technical risk, and sign-off with name."
        ),
    )
    proposal_type: str = Field(
        default="capability_showcase",
        description="Either 'question_response' or 'capability_showcase' based on the job description.",
    )
    key_selling_points: list[str] = Field(
        default_factory=list,
        description="Top 3-5 concrete reasons the freelancer is a strong fit for this specific job.",
    )
    estimated_duration: str = Field(
        description="Estimated project duration with phase breakdown, e.g. '3-4 weeks'.",
    )
    proposed_rate: float = Field(
        ge=0,
        description="Proposed hourly rate or fixed price for the job.",
    )
