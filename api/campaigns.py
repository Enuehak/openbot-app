import asyncio
from collections import Counter
import hmac
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

import browser_pool

router = APIRouter(prefix="/api/campaigns", tags=["campaigns"])

SITES = (
    {"name": "리뷰노트", "url": "https://www.reviewnote.co.kr/campaigns"},
    {"name": "클라우드리뷰", "url": "https://www.cloudreview.co.kr/"},
    {"name": "모단", "url": "https://www.modan.kr/"},
)
SITE_HREF_ALLOWLIST = {
    "클라우드리뷰": re.compile(r"^https://www\.cloudreview\.co\.kr/campaign/detail/\d+$"),
    "리뷰노트": re.compile(r"^https://www\.reviewnote\.co\.kr/campaigns/\d+$"),
    "모단": re.compile(r"^https://(www\.)?modan\.kr/campaigns/\d+$"),
}
EXCLUSIONS = (
    ("페이백", "페이백(내 돈 먼저 내는 형)"),
    ("선결제", "선결제"),
    ("구매형", "구매형"),
    ("구매평", "구매평"),
    ("결제 후", "결제 후"),
    ("얼굴", "얼굴 노출"),
    ("여성 전용", "여성 전용"),
    ("여성만", "여성 전용"),
    ("릴스", "릴스 전용"),
    ("앱 설치", "앱 설치 전용"),
    ("앱설치", "앱 설치 전용"),
    ("성인", "성인"),
    ("계좌", "계좌"),
)
BEAUTY_BOOSTS = ("겔", "하이드로겔", "물광", "미백", "모공", "PDRN", "엑토인", "히알루론", "나이아신아마이드", "필름팩")
SHEET_DEMOTERS = ("부직포", "시트팩")
TAG_RE = re.compile(r"<[^>]*>")
HANGUL_RE = re.compile(r"[가-힣]")
BRACKET_TAG_RE = re.compile(r"\[[^\]]+\]")
SPACE_RE = re.compile(r"\s+")
REGION_TAG_RE = re.compile(
    r"\[(?:서울|인천|경기|강원|충북|충남|대전|세종|전북|전남|광주|대구|경북|부산|울산|경남|제주)"
    r"(?:[/\s][가-힣]+)?\]|\[[가-힣]+(?:구|시|군|읍|면|동)\]"
)
VALUE_RE = re.compile(r"(?<!\d)(\d[\d,]*)\s*(원|P)(?![A-Za-z])", re.IGNORECASE)
TITLE_META_PATTERNS = (
    re.compile(r"^\d+\s*일\s*남음$"),
    re.compile(r"^D\s*-?\s*Day$", re.IGNORECASE),
    re.compile(r"^D\s*-\s*\d+$", re.IGNORECASE),
    re.compile(r"^신청\s*[\d,]+\s*/\s*[\d,]+$"),
    re.compile(r"^(배송형|방문형|기자단|구매평|숏폼)$"),
    re.compile(r"^[\d,]+\s*(원|P)$", re.IGNORECASE),
)
PARTICIPATION_META_RE = re.compile(r"^\d+\s*인\s*참여")
DAYS_RE = re.compile(r"(\d+)\s*일\s*남음")
D_RE = re.compile(r"\bD\s*-\s*(\d+)\b", re.IGNORECASE)
D_DAY_RE = re.compile(r"\bD\s*-\s*DAY\b", re.IGNORECASE)
SCAN_INTERVAL_SECONDS = 120
JOB_TTL_SECONDS = 1800


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    passcode: str = Field(default="", max_length=256)

    @model_validator(mode="before")
    @classmethod
    def accept_pass_key(cls, value: Any) -> Any:
        if isinstance(value, dict) and "pass" in value:
            data = dict(value)
            data["passcode"] = data.pop("pass")
            return data
        return value


@dataclass
class CampaignJob:
    id: str
    state: str
    created_at: float
    sites: list[dict[str, Any]]
    items: list[dict[str, Any]] = field(default_factory=list)
    summary: str | None = None
    error: str | None = None
    finished_at: float | None = None
    task: asyncio.Task | None = field(default=None, repr=False)


jobs: dict[str, CampaignJob] = {}
active = False
last_scan_started: float | None = None
scan_lock = asyncio.Lock()


def configured() -> bool:
    return True


def reset_campaign_state() -> None:
    global active, last_scan_started
    for job in jobs.values():
        if job.task and not job.task.done():
            job.task.cancel()
    jobs.clear()
    active = False
    last_scan_started = None


def _prune_jobs(now: float | None = None) -> None:
    now = now if now is not None else time.time()
    for job_id, job in list(jobs.items()):
        if job.finished_at is not None and now - job.finished_at > JOB_TTL_SECONDS:
            jobs.pop(job_id, None)


def _campaign_type(text: str) -> str:
    lower = text.casefold()
    if "방문" in lower or REGION_TAG_RE.search(text):
        return "방문형"
    if any(term in lower for term in ("기자단", "원고료")):
        return "기자단"
    if any(term in lower for term in ("배송형", "배송", "택배", "제품 제공", "[재택]")):
        return "배송형"
    return "기타"


def _normalize_campaign_href(site: dict[str, str], href: Any) -> str | None:
    try:
        parts = urlsplit(str(href or "").strip())
        normalized = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        return None
    pattern = SITE_HREF_ALLOWLIST.get(site["name"])
    if pattern is None or not pattern.fullmatch(normalized):
        return None
    return normalized


def _campaign_cards(site: dict[str, str], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result = []
    for card in cards:
        href = _normalize_campaign_href(site, card.get("href"))
        text = str(card.get("text") or "").strip()
        title = _campaign_title(text)
        if href is None or title is None or href in seen:
            continue
        seen.add(href)
        result.append({**card, "href": href, "title": title})
    return result


def _campaign_title(text: str) -> str | None:
    lines = []
    for line in text.splitlines():
        cleaned = SPACE_RE.sub(" ", TAG_RE.sub("", line)).strip()
        if cleaned and not any(pattern.fullmatch(cleaned) for pattern in TITLE_META_PATTERNS) \
                and not PARTICIPATION_META_RE.match(cleaned):
            lines.append(cleaned)
    tagged = next((line for line in lines if BRACKET_TAG_RE.match(line)), None)
    if tagged:
        return tagged[:80]
    return next((line[:80] for line in lines if len(line) >= 4 and HANGUL_RE.search(line)), None)


def classify_card(site: str, card: dict[str, Any]) -> dict[str, Any] | None:
    raw_text = str(card.get("text") or "").strip()
    lower = raw_text.casefold()
    title = card.get("title")
    if not isinstance(title, str) or not title:
        title = _campaign_title(raw_text)
    if title is None:
        return None
    campaign_type = _campaign_type(raw_text)
    exclusion = next(
        (reason for phrase, reason in EXCLUSIONS if phrase.casefold() in lower),
        None,
    )
    score = sum(2 for term in BEAUTY_BOOSTS if term.casefold() in lower)
    demoted = any(term.casefold() in lower for term in SHEET_DEMOTERS)
    if demoted:
        score -= 3 * sum(1 for term in SHEET_DEMOTERS if term.casefold() in lower)

    item: dict[str, Any] = {
        "site": site,
        "title": title,
        "text": raw_text[:200],
        "href": str(card.get("href") or ""),
        "type": campaign_type,
        "verdict": "제외" if exclusion else "후보",
        "score": score,
    }
    value_match = VALUE_RE.search(raw_text)
    if value_match:
        item["value"] = int(value_match.group(1).replace(",", ""))
        item["value_unit"] = "원" if value_match.group(2).casefold() == "원" else "P"
    days_match = DAYS_RE.search(raw_text) or D_RE.search(raw_text)
    if days_match:
        item["days_left"] = int(days_match.group(1))
    elif D_DAY_RE.search(raw_text):
        item["days_left"] = 0
    if exclusion:
        item["reason"] = exclusion
    notes = []
    if campaign_type == "방문형":
        notes.append("방문형 — 지역 확인 필요")
    if item.get("days_left") == 0:
        notes.append("오늘 마감")
    if demoted:
        notes.append("부직포 시트팩 비선호")
    if notes:
        item["note"] = " · ".join(notes)
    return item


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates = [item for item in items if item["verdict"] == "후보"]
    excluded = [item for item in items if item["verdict"] == "제외"]
    candidates.sort(
        key=lambda item: (
            0 if item["type"] == "배송형" else 1,
            1 if item.get("days_left") == 0 else 0,
            -item["score"],
            -item.get("value", 0),
        )
    )
    return candidates + excluded


def summarize(items: list[dict[str, Any]]) -> str:
    candidates = [item for item in items if item["verdict"] == "후보"]
    if not candidates:
        return "조건에 맞는 후보가 없습니다."

    delivery_count = sum(item["type"] == "배송형" for item in candidates)
    highlights = []
    for item in candidates[:3]:
        details = [item["type"]]
        if "value" in item:
            value = f"{item['value']:,}"
            details.append(f"{value}{item['value_unit']}" if item.get("value_unit") else value)
        if "days_left" in item:
            details.append(f"D-{item['days_left']}")
        highlights.append(f"{item['title']}({', '.join(details)})")

    summary = f"승범님, 후보 {len(candidates)}개 중 배송형 {delivery_count}개입니다. "
    summary += f"먼저 볼 만한 것: {', '.join(highlights)}."

    excluded = [item for item in items if item["verdict"] == "제외"]
    if not excluded:
        return summary + " 제외 0개입니다."
    reasons = Counter(item["reason"] for item in excluded if item.get("reason"))
    if reasons:
        return summary + f" 제외 {len(excluded)}개는 대부분 {reasons.most_common(1)[0][0]}입니다."
    return summary + f" 제외 {len(excluded)}개입니다."


async def _read_site(site: dict[str, str], status: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        result = await browser_pool.cards(site["url"])
        cards = result.get("cards")
        cards = cards if isinstance(cards, list) else []
        valid_cards = [card for card in cards if isinstance(card, dict)]
        real_cards = _campaign_cards(site, valid_cards)
        items = [item for card in real_cards if (item := classify_card(site["name"], card)) is not None]
        status.update(state="done", count=len(items))
        return items
    except Exception:
        status.update(state="failed", count=0)
        return []


async def run_scan(job: CampaignJob) -> CampaignJob:
    job.state = "running"
    try:
        groups = await asyncio.gather(
            *(_read_site(site, state) for site, state in zip(SITES, job.sites))
        )
        job.items = sort_items([item for group in groups for item in group])
        job.summary = summarize(job.items)
        job.state = "done"
    except Exception:
        job.state = "error"
        job.error = "scan_failed"
    finally:
        job.finished_at = time.time()
    return job


def _new_job() -> CampaignJob:
    return CampaignJob(
        id=uuid.uuid4().hex,
        state="running",
        created_at=time.time(),
        sites=[{"name": site["name"], "state": "reading", "count": 0} for site in SITES],
    )


async def _run_background(job: CampaignJob) -> None:
    global active
    try:
        await run_scan(job)
    finally:
        async with scan_lock:
            active = False
        _prune_jobs()


async def scan_direct() -> dict[str, Any]:
    job = await run_scan(_new_job())
    return _public_job(job)


def _public_job(job: CampaignJob) -> dict[str, Any]:
    result = {
        "state": job.state,
        "sites": [{"name": site["name"], "state": site["state"], "count": site["count"]} for site in job.sites],
        "items": job.items,
    }
    if job.summary:
        result["summary"] = job.summary
    if job.error:
        result["error"] = job.error
    return result


@router.post("/scan")
async def start_scan(request: ScanRequest):
    global active, last_scan_started
    # 소유자 비밀번호 체계는 제거됐다: 스캔은 세션 없이 바로 시작한다.
    # 남용 방지는 아래 120초 간격 제한과 동시 1건 제한으로 한다.

    async with scan_lock:
        if active:
            raise HTTPException(status_code=429, detail="busy", headers={"Retry-After": "120"})
        now = time.monotonic()
        if last_scan_started is not None:
            remaining = SCAN_INTERVAL_SECONDS - (now - last_scan_started)
            if remaining > 0:
                raise HTTPException(
                    status_code=429,
                    detail="busy",
                    headers={"Retry-After": str(max(1, math.ceil(remaining)))},
                )
        active = True
        last_scan_started = now
        _prune_jobs()
        job = _new_job()
        jobs[job.id] = job
        job.task = asyncio.create_task(_run_background(job))
    return {"id": job.id}


@router.get("/{job_id}")
async def get_scan(job_id: str):
    _prune_jobs()
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return _public_job(job)
