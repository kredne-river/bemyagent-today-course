from datetime import date as Date, time as Time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)


class OutingRequest(Model):
    region_or_origin: str | None = None
    is_origin_specific: bool = False
    delegate_district: bool = False
    date: str
    start_time: str
    end_time_limit: str | None = None
    duration_hours: float = Field(default=4.0, gt=0, le=12)
    companion_type: Literal["flirt", "couple", "friends"] = "couple"
    party_size: int = Field(default=2, ge=1, le=100)
    budget_amount: int | None = Field(default=None, ge=0)
    budget_scope: Literal["total", "per_person"] = "total"
    budget_is_hard_cap: bool = False
    transport: Literal["walk"] = "walk"
    preferences: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    variant: int = Field(default=0, ge=0)

    @field_validator("date")
    @classmethod
    def valid_date(cls, value: str) -> str:
        return Date.fromisoformat(value).isoformat()

    @field_validator("start_time", "end_time_limit")
    @classmethod
    def valid_time(cls, value: str | None) -> str | None:
        if value is not None and (len(value) != 5 or Time.fromisoformat(value).strftime("%H:%M") != value):
            raise ValueError("시각은 HH:MM 형식이어야 합니다.")
        return value


class AppliedAssumptions(Model):
    date_confirmed: str
    start_time_confirmed: str
    meeting_basis: str
    defaults_applied: list[str] = Field(default_factory=list)
    start_time_notice: str | None = None
    weather_base_time_kst: str | None = None
    sunset_time_kst: str | None = None


class WeatherInfo(Model):
    status: Literal["severe", "normal", "pleasant", "out_of_range", "fetch_failed"]
    label: str
    temperature_c: float | None = None
    precipitation_prob: int | None = Field(default=None, ge=0, le=100)
    precipitation_type: str | None = None
    wind_ms: float | None = None
    base_time_kst: str | None = None
    adjustment_note: str | None = None


class TopPick(Model):
    course_id: str | None = None
    reason: str


class PlanB(Model):
    place_id: str
    source: Literal["tour_api", "seoul_event"]
    name: str
    category_label: str
    address: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    walk_min_estimate: int = Field(ge=0)
    fee_label: str
    kakao_directions_url: str


class Stop(Model):
    order: int = Field(ge=1)
    place_id: str
    source: Literal["tour_api", "seoul_event"]
    name: str
    category: Literal["restaurant", "cafe", "exhibition", "attraction", "activity", "shopping"]
    category_label: str
    indoor: bool
    address: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    start_time: str
    end_time: str
    stay_min: int = Field(gt=0)
    fee_type: Literal["official", "estimated", "check_required"]
    fee_label: str
    cost_per_person_min: int = Field(ge=0)
    cost_per_person_max: int = Field(ge=0)
    hours_note: str
    detail_url: str
    kakao_directions_url: str
    image_url: str | None = None
    image_copyright_type: Literal["Type1", "Type3", "unknown"] = "unknown"
    spot_summary: str | None = None
    spot_overview: str | None = None
    plan_b: PlanB | None = None


class Leg(Model):
    from_name: str
    to_name: str
    from_lat: float
    from_lng: float
    to_lat: float
    to_lng: float
    walk_min_estimate: int = Field(ge=0)
    walk_m_estimate: int = Field(ge=0)
    verification_status: Literal["verified_walk_route", "estimated_fallback"] = "estimated_fallback"
    verification_label: str = "도보 추정"


class Course(Model):
    course_id: str
    title: str
    axis_label: str
    district_name: str
    start_time: str
    end_time: str
    total_duration_min: int
    total_walk_min_estimate: int
    total_walk_m_estimate: int
    cost_total_min: int
    cost_total_max: int
    cost_per_person_min: int
    cost_per_person_max: int
    cost_basis_note: str
    weather_fit_note: str
    relaxed_note: str | None = None
    stops: list[Stop]
    legs: list[Leg]


class DiffSummary(Model):
    mode: Literal["replace_spot", "modify_request", "surprise_variant"]
    target_course_id: str | None = None
    replaced_stop_order: int | None = None
    previous_stop_name: str | None = None
    new_stop_name: str | None = None
    previous_end_time: str | None = None
    new_end_time: str | None = None
    previous_cost_range: str | None = None
    new_cost_range: str | None = None
    summary_text: str


class CoursePlan(Model):
    course_code: str
    created_at_kst: str
    board_url: str
    parent_course_code: str | None = None
    request: OutingRequest
    applied_assumptions: AppliedAssumptions
    weather: WeatherInfo
    top_pick: TopPick
    courses: list[Course] = Field(default_factory=list)
    relaxed_alternatives: list[Course] = Field(default_factory=list)
    edit_template_line: str
    disclaimers: list[str] = Field(default_factory=list)
    diff_summary: DiffSummary | None = None


class Place(Model):
    place_id: str
    source: Literal["tour_api", "seoul_event"] = "tour_api"
    name: str
    category: Literal["restaurant", "cafe", "exhibition", "attraction", "activity", "shopping"]
    indoor: bool
    address: str = ""
    lat: float = Field(ge=33, le=39)
    lng: float = Field(ge=124, le=132)
    fee_type: Literal["official", "estimated", "check_required"] = "estimated"
    fee_label: str = "업종별 추정 비용"
    cost_min: int = Field(default=0, ge=0)
    cost_max: int = Field(default=0, ge=0)
    hours_note: str = "방문 전 영업시간·휴무 확인 필요"
    opens_min: int | None = None
    closes_min: int | None = None
    event_start: str | None = None
    event_end: str | None = None
    closed_weekdays: list[int] = Field(default_factory=list)
    break_intervals: list[tuple[int, int]] = Field(default_factory=list)
    detail_url: str = ""
    image_url: str | None = None
    image_copyright_type: Literal["Type1", "Type3", "unknown"] = "unknown"
    summary: str | None = None
    overview: str | None = None
    tags: list[str] = Field(default_factory=list)
