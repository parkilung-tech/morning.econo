"""아침 카드뉴스(post.json) → 스레드 요약 글 작성 + 스레드 API로 게시.

양식:
  ☕ N월 N일 출근길 경제 한 잔

  1️⃣ (분야 태그)
  핵심 내용 1~2문장, '~해요/~중' 말투
  ... (5️⃣까지)

  📌 이번 주 체크
  독자가 해볼 행동 1~2개를 쉼표로

  카드뉴스로 자세히 보기 👉 @morning.econo
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
HOST = "https://graph.threads.net"
MAX_LEN = 500  # 스레드 글 최대 글자 수
NUMS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣"]

PROMPT = """아래는 오늘 인스타 카드뉴스에 올린 경제 뉴스 {n}개야. 스레드에 올릴 짧은 요약을 만들어줘.

규칙:
- 뉴스마다 summary 한 줄: 핵심 내용 1~2문장, '~해요/~중' 말투, 45자 이내. 숫자가 있으면 넣어.
- 카드에 있는 사실만 쓰고 추측·과장·투자 권유 금지.
- check: 이번 주에 독자가 직접 해볼 수 있는 행동 1~2개를 쉼표로 이은 한 줄, 40자 이내 (예: 내 대출 금리 확인, 연금 속 반도체 비중 점검).
{offday}- 문자열 안에 큰따옴표 쓰지 마.

뉴스:
{items}

아래 JSON만 출력해 (설명·코드블록 없이). summaries 배열에는 뉴스 순서대로 정확히 {n}개를 넣어:
{{"summaries": ["...", "..."], "check": "..."}}
"""
AI_TRIES = 3  # AI 요약이 형식에 안 맞으면 다시 요청하는 횟수
OFFDAY = "- 오늘은 쉬는 날이라 '출근', '출근길', '퇴근길' 같은 말은 쓰지 마.\n"


def _header(cfg: dict, post: dict) -> str:
    from .dayoff import brand_name
    now = datetime.now(KST)
    if post.get("weekly"):
        return f"☕ {now.month}월 {now.day}일 이번 주 경제 총정리"
    return f"☕ {now.month}월 {now.day}일 {brand_name(cfg)}"


def _parse(text: str) -> dict:
    """AI 응답에서 JSON 객체만 꺼낸다. 코드블록·앞뒤 설명이 붙어도 처리."""
    import json_repair

    start, end = text.find("{"), text.rfind("}")
    if start == -1:
        raise ValueError(f"응답에 JSON이 없음: {text[:120]!r}")
    data = json_repair.loads(text[start:end + 1] if end > start else text[start:])
    if isinstance(data, list):  # [{...}] 처럼 감싸서 준 경우
        data = next((d for d in data if isinstance(d, dict)), None)
    if not isinstance(data, dict):
        raise ValueError(f"JSON 형식이 아님: {text[:120]!r}")
    return data


def _ai_parts(cfg: dict, post: dict) -> tuple[list[str], str] | None:
    """Claude로 뉴스별 한 줄 요약 + '이번 주 체크' 작성.

    형식이 틀리면 최대 AI_TRIES번 다시 요청하고, 그래도 일부만 맞으면
    빠진 뉴스만 카드 문장으로 채운다. 아예 실패하면 None.
    """
    try:
        import anthropic
        from .dayoff import is_day_off

        items = post["items"]
        listing = "\n".join(
            f"{i+1}. [{it['tag']}] {it['headline']}: {' / '.join(it['points'])}" for i, it in enumerate(items)
        )
        prompt = PROMPT.format(n=len(items), items=listing, offday=OFFDAY if is_day_off(cfg=cfg) else "")
        client = anthropic.Anthropic()
    except Exception as err:  # noqa: BLE001
        print(f"::warning::스레드 요약 AI 준비 실패, 기본 요약 사용: {err}")
        return None

    best: tuple[list[str], str] | None = None
    last_err: Exception | None = None
    for attempt in range(1, AI_TRIES + 1):
        try:
            msg = client.messages.create(
                model=cfg["model"], max_tokens=2000, messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(b.text for b in msg.content if b.type == "text")
            data = _parse(text)
            raw = data.get("summaries") or []
            if isinstance(raw, str):
                raw = [raw]
            sums = [str(s).strip() for s in raw if str(s).strip()]
            check = str(data.get("check") or "").strip()
            if len(sums) == len(items):
                return sums, check
            last_err = ValueError(f"요약 개수가 안 맞음: {len(sums)}/{len(items)}")
            if sums and (best is None or len(sums) > len(best[0])):
                best = (sums, check)
        except Exception as err:  # noqa: BLE001
            last_err = err
        print(f"스레드 요약 AI {attempt}회차 실패: {last_err}")

    if best:  # 일부라도 받았으면 빠진 뉴스만 카드 문장으로 채움
        sums, check = best
        sums = (sums + [it["points"][0] for it in items[len(sums):]])[:len(items)]
        print(f"::warning::스레드 요약 일부만 AI로 작성({len(best[0])}/{len(items)}), 나머지는 카드 문장 사용")
        return sums, check
    print(f"::warning::스레드 요약 AI 작성 실패, 기본 요약 사용: {last_err}")
    return None


def compose(cfg: dict, post: dict) -> str:
    items = post["items"]
    parts = _ai_parts(cfg, post)
    if parts:
        sums, check = parts
    else:  # 카드 문장 그대로 활용
        sums = [it["points"][0] for it in items]
        check = items[0]["points"][-1] if items[0]["points"] else ""
    handle = cfg.get("handle", "@morning.econo")

    def build(long: bool) -> str:
        lines = [_header(cfg, post), ""]
        for i, (it, s) in enumerate(zip(items, sums)):
            if not long:  # 길면 첫 문장만
                s = re.split(r"(?<=[요중다])[,.]?\s", s, maxsplit=1)[0]
            lines += [f"{NUMS[i]} {it['tag']}", s, ""]
        if check:
            lines += ["📌 이번 주 체크", check, ""]
        lines.append(f"카드뉴스로 자세히 보기 👉 {handle}")
        return "\n".join(lines)

    text = build(True)
    if len(text) > MAX_LEN:
        text = build(False)
    if len(text) > MAX_LEN:  # 그래도 길면 체크 줄을 줄임
        check = check.split(",")[0]
        text = build(False)
    return text[:MAX_LEN]


class Threads:
    def __init__(self, version: str = "v1.0"):
        self.token = os.environ["THREADS_ACCESS_TOKEN"]
        self.user_id = os.environ.get("THREADS_USER_ID") or "me"
        self.base = f"{HOST}/{version}"

    def _post(self, path, **params):
        params["access_token"] = self.token
        r = requests.post(f"{self.base}/{path}", data=params, timeout=60)
        if not r.ok:
            raise RuntimeError(f"스레드 API 오류 {r.status_code}: {r.text}")
        return r.json()

    def _wait_ready(self, cid, tries=24):
        for _ in range(tries):
            r = requests.get(f"{self.base}/{cid}",
                             params={"fields": "status,error_message", "access_token": self.token},
                             timeout=30).json()
            status = r.get("status")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"스레드 컨테이너 실패: {r}")
            time.sleep(5)
        raise TimeoutError("스레드 컨테이너 준비 시간 초과")

    def _create(self, text: str, image_urls: list[str] | None) -> str:
        if image_urls:
            children = [self._post(f"{self.user_id}/threads", media_type="IMAGE",
                                   image_url=u, is_carousel_item="true")["id"] for u in image_urls[:20]]
            for cid in children:
                self._wait_ready(cid)
            c = self._post(f"{self.user_id}/threads", media_type="CAROUSEL",
                           children=",".join(children), text=text)
        else:
            c = self._post(f"{self.user_id}/threads", media_type="TEXT", text=text)
        self._wait_ready(c["id"])
        return c["id"]

    def publish(self, text: str, image_urls: list[str] | None = None) -> str:
        # 스레드 API는 컨테이너가 FINISHED여도 바로 게시하면 'Media Not Found'(code 24)가
        # 가끔 나는 문제가 있어서, 잠시 기다렸다가 여러 번 재시도하고
        # 그래도 안 되면 컨테이너를 새로 만들어 한 번 더 시도한다.
        last_err = None
        for round_no in range(2):
            cid = self._create(text, image_urls)
            for wait in (5, 10, 20, 30):
                time.sleep(wait)
                try:
                    return self._post(f"{self.user_id}/threads_publish", creation_id=cid)["id"]
                except RuntimeError as e:
                    last_err = e
                    print(f"스레드 게시 재시도 (컨테이너 {round_no + 1}회차, {wait}초 대기 후 실패): {e}")
        raise last_err
