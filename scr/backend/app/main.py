
import base64
import json
import logging
import os
import zlib
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal

import jwt
from jwt import InvalidTokenError
from fastapi import FastAPI, HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from .database import engine, origins, production, SessionLocal, SavedTrip, User
from .services.ai_service import fallback_itinerary, generate, mark_overnight_stays
from .services.itinerary_quality import UNAVAILABLE_MESSAGE, assess_itinerary
from .services.budget_optimizer import build_budget_optimization
from .services.optimizer import compare_routes, route_comparison
from .services.api_budget import with_itinerary_api_budget
from .services.maps_service import valid_coordinates
from .services.trip_routes import build_trip_routes
from .routers.auth import router as auth_router


# Xac thuc JWT
security = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security)
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Vui lòng đăng nhập để tiếp tục"
        )

    secret = os.getenv("JWT_SECRET_KEY", "")

    if not secret:
        raise HTTPException(
            status_code=500,
            detail="Máy chủ chưa cấu hình JWT"
        )

    try:
        payload = jwt.decode(
            credentials.credentials,
            secret,
            algorithms=["HS256"],
            options={"require": ["exp", "sub"]}
        )

        user_id = int(payload["sub"])

    except (InvalidTokenError, ValueError, KeyError, TypeError):
        raise HTTPException(
            status_code=401,
            detail="Phiên đăng nhập không hợp lệ hoặc đã hết hạn"
        )

    with SessionLocal() as db:
        user = db.get(User, user_id)

        if user is None:
            raise HTTPException(
                status_code=401,
                detail="Tài khoản không tồn tại"
            )

        return user.id


# Khoi tao co so du lieu
@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except OperationalError:
        if production:
            raise RuntimeError("Database unavailable") from None
        logging.getLogger(__name__).warning('Database unavailable during startup')
    yield


app = FastAPI(
    title="AI Travel Planner API",
    lifespan=lifespan
)

app.include_router(auth_router)


@app.exception_handler(RequestValidationError)
async def invalid_input(request, exc):
    # FastAPI's default validation errors can echo the submitted password.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(error["loc"]), "type": error["type"], "msg": "Thông tin không hợp lệ"}
        for error in exc.errors()
    ]})


@app.exception_handler(OperationalError)
async def database_unavailable(request, exc):
    return JSONResponse(status_code=503, content={'detail': 'Cơ sở dữ liệu đang tạm thời không khả dụng. Vui lòng thử lại sau.'})


# CORS cho ReactJS
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


PlaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


class TripInput(BaseModel):
    departure: PlaceName
    destination: PlaceName
    days: int = Field(ge=1, le=7)
    budget: int = Field(ge=100000, le=1000000000)
    people: int = Field(ge=1, le=10)
    transport: Literal['driving', 'motorbike', 'bus', 'train', 'flight', 'taxi', 'bicycling', 'walking'] = 'driving'
    preferences: list[str] = Field(default_factory=list)
    sightseeing_services: list[PlaceName] = Field(default_factory=list, max_length=10)
    departure_date: date | None = None
    departure_time: Annotated[str, StringConstraints(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')] | None = None
    return_time: Annotated[str, StringConstraints(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')] | None = None

    @field_validator('departure', 'destination')
    @classmethod
    def contains_place_name(cls, value):
        if not any(character.isalpha() for character in value):
            raise ValueError('Tên địa phương phải có chữ cái.')
        return value


class SaveInput(BaseModel):
    itinerary: dict
    mode: str = "unknown"
    warnings: list[str] = Field(default_factory=list)


def _saved_payload(data):
    # Existing MySQL installations use a TEXT column with a 65,535-byte limit.
    limit = 65_535
    payload = data.model_dump_json().encode('utf-8')
    if len(payload) <= limit:
        return payload.decode('utf-8')
    compressed = 'zlib:' + base64.b64encode(zlib.compress(payload)).decode('ascii')
    if len(compressed) <= limit:
        return compressed

    compact = data.model_dump(mode='json')
    route = compact['itinerary'].get('trip_route') or {}
    if route:
        for leg in route.get('legs', []):
            leg.pop('geometry', None)
        route['geometry_omitted'] = True
    payload = json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    compressed = 'zlib:' + base64.b64encode(zlib.compress(payload)).decode('ascii')
    if len(compressed) > limit:
        raise HTTPException(status_code=413, detail='Lịch trình vượt quá dung lượng lưu trữ.')
    return compressed


# 1. Kiem tra Backend
@app.get("/api/health")
def health():
    return {"status": "ok"}


# 2. Tao lich trinh AI va so sanh tuyen duong
@app.post("/api/itineraries/generate")
@with_itinerary_api_budget
def create_itinerary(data: TripInput):
    try:
        result = generate(data)
    except HTTPException as error:
        if error.status_code not in (429, 502, 503, 504):
            raise
        result = fallback_itinerary(data, ['Không nhận được lịch hợp lệ từ Gemini. Đã dùng dữ liệu tại điểm đến.'])
    issues = assess_itinerary(result, data)
    if issues and result.get('mode') == 'ai':
        result = fallback_itinerary(data, ['Lịch AI chưa khả thi. Đã xếp lại từ danh mục địa điểm.'])
        issues = assess_itinerary(result, data)
    if issues:
        logging.getLogger(__name__).warning('Itinerary rejected days=%d reasons=%s', data.days, issues)
        raise HTTPException(status_code=503, detail=UNAVAILABLE_MESSAGE)
    ai_budget_suggestions = result.pop('budget_suggestions', [])
    itinerary = result.get("itinerary", {})
    itinerary["people"] = data.people

    total_before_km = 0
    total_after_km = 0
    total_before_minutes = 0
    total_after_minutes = 0

    compared_days = 0
    complete_days = 0
    total_activities = 0
    valid_activities = 0
    compared_activities = 0

    days = itinerary.get("days", [])

    for day in days:
        activities = day.get("activities", [])

        total_activities += len(activities)

        valid_points = [
            a for a in activities
            if valid_coordinates(a)
        ]

        valid_activities += len(valid_points)

        timing = day.get('timing')
        if timing is None:
            comparison = None if itinerary.get('trip_route') or day.get('route_summary') else compare_routes(activities, data.transport)
        else:
            before, after = timing['before_local_travel'], timing['local_travel']
            comparison = (
                route_comparison(before, after, timing['before_order'], timing['after_order'],
                                 len(timing['after_order']), applied=timing['applied'])
                if before and after and before['source'] == after['source'] == 'osrm'
                else None
            )

        day["route_comparison"] = comparison

        if comparison is not None:
            compared_days += 1
            compared_activities += len(valid_points)

            if len(valid_points) == len(activities):
                complete_days += 1

            total_before_km += comparison["before"]["distance_km"]
            total_after_km += comparison["after"]["distance_km"]

            total_before_minutes += comparison["before"]["duration_minutes"]
            total_after_minutes += comparison["after"]["duration_minutes"]

    saved_km = round(
        total_before_km - total_after_km, 1
    )

    saved_minutes = (
        total_before_minutes - total_after_minutes
    )

    improvement = (
        round(saved_km / total_before_km * 100, 2)
        if total_before_km > 0
        else 0
    )

    coverage_percent = (
        round(valid_activities / total_activities * 100, 1)
        if total_activities > 0
        else 0
    )

    itinerary["optimization_summary"] = {
        "available": compared_days > 0,
        "compared_days": compared_days,
        "complete_days": complete_days,
        "total_days": len(days),

        "total_activities": total_activities,
        "valid_activities": valid_activities,
        "compared_activities": compared_activities,
        "excluded_activities": total_activities - valid_activities,
        "coverage_percent": coverage_percent,

        "partial_data": valid_activities < total_activities,

        "before_distance_km": round(total_before_km, 1),
        "after_distance_km": round(total_after_km, 1),

        "before_duration_minutes": total_before_minutes,
        "after_duration_minutes": total_after_minutes,

        "saved_km": saved_km,
        "saved_minutes": saved_minutes,
        "improvement_percent": improvement,

        "applied": any(day.get('timing', {}).get('applied') for day in days)
    }

    itinerary["budget_optimization"] = build_budget_optimization(
        itinerary,
        data,
        ai_budget_suggestions
    )

    return result


# 3. Luu lich trinh (bat buoc dang nhap)
@app.post("/api/trips/save")
def save_trip(
    data: SaveInput,
    user_id: int = Depends(get_current_user)
):
    days = data.itinerary.get("days")
    route = data.itinerary.get('trip_route')
    # Older clients can save a route on its own, without a daily schedule.
    if 'days' not in data.itinerary and isinstance(route, dict):
        legs = route.get('legs')
        valid = isinstance(legs, list) and bool(legs) and all(isinstance(leg, dict) and leg for leg in legs)
    else:
        valid = (isinstance(days, list) and all(
            isinstance(day, dict) and isinstance(day.get('activities'), list)
            and all(isinstance(item, dict) and item for item in day['activities']) for day in days
        ) and any(day['activities'] for day in days))
    if not valid:
        raise HTTPException(422, "Lịch trình chưa có hoạt động hợp lệ")
    with SessionLocal() as db:
        trip = SavedTrip(
            user_id=user_id,
            destination=str(
                data.itinerary.get("destination", "")
            )[:100],
            payload=_saved_payload(data)
        )

        db.add(trip)
        db.commit()
        db.refresh(trip)

        return {
            "id": trip.id,
            "message": "Lưu lịch trình thành công"
        }


def _read_saved_payload(stored):
    if stored.startswith('zlib:'):
        stored = zlib.decompress(base64.b64decode(stored.removeprefix('zlib:')))
    return json.loads(stored)


def _trip_preview(trip):
    preview = dict(id=trip.id, destination=trip.destination, created_at=trip.created_at)
    try:
        plan = _read_saved_payload(trip.payload).get('itinerary') or {}
        budget = plan.get('budget_summary') or {}
        preview.update(departure=plan.get('departure'), days=len(plan.get('days') or []),
                       people=plan.get('people'), transport=plan.get('transport'),
                       estimated_total=budget.get('estimated_total', plan.get('total_estimated_cost')),
                       is_complete=budget.get('is_complete'))
    except (ValueError, TypeError, AttributeError, zlib.error):
        # An unreadable legacy payload must not hide other trips.
        pass
    return preview


# 4. Lay lich trinh cua tai khoan dang nhap
@app.get("/api/trips")
def list_trips(
    user_id: int = Depends(get_current_user)
):
    with SessionLocal() as db:
        trips = db.scalars(
            select(SavedTrip)
            .where(SavedTrip.user_id == user_id)
            .order_by(SavedTrip.id.desc())
        ).all()

        return [_trip_preview(trip) for trip in trips]


# 5. Xem chi tiet lich trinh
@app.get("/api/trips/{trip_id}")
def get_trip(
    trip_id: int,
    user_id: int = Depends(get_current_user)
):
    with SessionLocal() as db:
        trip = db.scalar(
            select(SavedTrip).where(
                SavedTrip.id == trip_id,
                SavedTrip.user_id == user_id
            )
        )

        if trip is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy lịch trình"
            )

        try:
            payload = _read_saved_payload(trip.payload)
        except (ValueError, TypeError, AttributeError, zlib.error):
            raise HTTPException(422, "Không thể đọc dữ liệu lịch trình đã lưu") from None
        if not isinstance(payload, dict) or not isinstance(payload.get('itinerary'), dict):
            raise HTTPException(422, "Dữ liệu lịch trình đã lưu không hợp lệ")
        itinerary = payload.get('itinerary')
        if isinstance(itinerary, dict):
            if not itinerary.get('trip_route'):
                itinerary['trip_route'] = build_trip_routes(itinerary)
            mark_overnight_stays(itinerary.get('days') or [], itinerary['trip_route'])
        return payload


# 6. Xoa lich trinh
@app.delete("/api/trips/{trip_id}")
def delete_trip(
    trip_id: int,
    user_id: int = Depends(get_current_user)
):
    with SessionLocal() as db:
        trip = db.scalar(
            select(SavedTrip).where(
                SavedTrip.id == trip_id,
                SavedTrip.user_id == user_id
            )
        )

        if trip is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy lịch trình hoặc không có quyền xóa"
            )

        db.delete(trip)
        db.commit()

        return {
            "message": "Xóa lịch trình thành công",
            "id": trip_id
        }
