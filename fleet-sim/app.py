"""fleet-sim: a fictional shared-mobility fleet with three hardware vendors.

Every vendor speaks its own legacy format (see /legacy/{vendor}/feed). The
normalized API below is the layer Stratum puts on top: one vocabulary for all
vendors, and per-vehicle affordances that say what can be done right now.

All data is synthetic. Numbers are generated, not measured.
"""

from __future__ import annotations

import asyncio
import math
import os
import random
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Path, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

FLEET_SIZE = int(os.getenv("FLEET_SIZE", "300"))
SEED = int(os.getenv("FLEET_SEED", "42"))
TICK_SECONDS = float(os.getenv("FLEET_TICK_SECONDS", "2"))
CITY_CENTER = (43.7696, 11.2558)  # Florence

rng = random.Random(SEED)

Status = Literal["available", "in_ride", "low_battery", "maintenance"]
Action = Literal["unlock", "lock", "ring", "open_trunk"]

VENDORS = {
    "voltaride": {
        "vehicle_type": "e-scooter",
        "capabilities": ["unlock", "lock", "ring"],
        "legacy_format": "JSON, flat: imei, lat, lng, soc (0-1), st (0 idle, 1 ride, 2 fault)",
    },
    "kinetik": {
        "vehicle_type": "e-bike",
        "capabilities": ["unlock", "lock"],
        "legacy_format": "semicolon text: id;lat;lon;battery_mV;locked(0/1)",
    },
    "ruota": {
        "vehicle_type": "e-moped",
        "capabilities": ["unlock", "lock", "ring", "open_trunk"],
        "legacy_format": "nested JSON: device.id, gps.la/lo, battery.pct, state IDLE|RIDE|SERVICE",
    },
}

ZONES = {
    "centro-storico": {"name": "Centro storico", "lat": 43.7712, "lon": 11.2540, "radius_m": 1200},
    "oltrarno": {"name": "Oltrarno", "lat": 43.7640, "lon": 11.2470, "radius_m": 900},
    "campo-di-marte": {"name": "Campo di Marte", "lat": 43.7775, "lon": 11.2810, "radius_m": 1100},
    "novoli": {"name": "Novoli", "lat": 43.7900, "lon": 11.2230, "radius_m": 1300},
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def zone_of(lat: float, lon: float) -> str:
    best, best_d = "outside", float("inf")
    for zid, z in ZONES.items():
        d = haversine_m(lat, lon, z["lat"], z["lon"])
        if d <= z["radius_m"] and d < best_d:
            best, best_d = zid, d
    return best


class _Vehicle:
    def __init__(self, idx: int):
        self.vendor = rng.choice(list(VENDORS))
        self.id = f"{self.vendor[:3].upper()}-{idx:05d}"
        self.lat = CITY_CENTER[0] + rng.gauss(0, 0.012)
        self.lon = CITY_CENTER[1] + rng.gauss(0, 0.016)
        self.battery = rng.uniform(5, 100)
        self.status: str = "available"
        self.rate_per_min = rng.randint(2, 100)  # telemetry datapoints per minute
        self.heading = rng.uniform(0, 2 * math.pi)
        self.trail: deque = deque(maxlen=30)
        roll = rng.random()
        if roll < 0.04:
            self.status = "maintenance"
        elif roll < 0.12:
            self.status = "in_ride"
        self._refresh_battery_status()
        self.last_seen = time.time()
        self._record()

    def _refresh_battery_status(self):
        if self.status == "available" and self.battery < 15:
            self.status = "low_battery"
        elif self.status == "low_battery" and self.battery >= 15:
            self.status = "available"

    def _record(self):
        self.trail.append({"ts": round(time.time(), 1), "lat": round(self.lat, 6),
                           "lon": round(self.lon, 6), "battery_pct": round(self.battery, 1),
                           "status": self.status})

    def tick(self):
        if self.status == "in_ride":
            self.heading += rng.gauss(0, 0.4)
            step = rng.uniform(0.00005, 0.0002)
            self.lat += step * math.cos(self.heading)
            self.lon += step * math.sin(self.heading) * 1.4
            self.battery = max(0.0, self.battery - rng.uniform(0.05, 0.3))
            if rng.random() < 0.02 or self.battery < 3:
                self.status = "available"
        elif self.status == "available" and rng.random() < 0.004:
            self.status = "in_ride"
        elif self.status == "maintenance" and rng.random() < 0.005:
            self.status, self.battery = "available", 100.0
        elif self.status == "low_battery" and rng.random() < 0.003:
            self.status = "maintenance"
        self._refresh_battery_status()
        self.last_seen = time.time()
        self._record()

    def affordances(self) -> list[str]:
        caps = VENDORS[self.vendor]["capabilities"]
        out = []
        if "unlock" in caps and self.status == "available" and self.battery >= 15:
            out.append("unlock")
        if "lock" in caps and self.status == "in_ride":
            out.append("lock")
        if "ring" in caps and self.status != "in_ride":
            out.append("ring")
        if "open_trunk" in caps and self.status == "available":
            out.append("open_trunk")
        return out

    def view(self) -> "Vehicle":
        return Vehicle(
            id=self.id, vendor=self.vendor, vehicle_type=VENDORS[self.vendor]["vehicle_type"],
            lat=round(self.lat, 6), lon=round(self.lon, 6), battery_pct=round(self.battery, 1),
            status=self.status, zone=zone_of(self.lat, self.lon),
            last_seen=round(self.last_seen, 1), affordances=self.affordances(),
        )


FLEET: dict[str, _Vehicle] = {}


def _build_fleet():
    FLEET.clear()
    for i in range(FLEET_SIZE):
        v = _Vehicle(i)
        FLEET[v.id] = v


async def _simulate():
    while True:
        await asyncio.sleep(TICK_SECONDS)
        for v in FLEET.values():
            v.tick()


@asynccontextmanager
async def lifespan(_: FastAPI):
    _build_fleet()
    task = asyncio.create_task(_simulate())
    yield
    task.cancel()


app = FastAPI(
    title="fleet-sim",
    version="1.0.0",
    description="Fictional shared-mobility fleet (Florence) with three hardware vendors. "
                "All data is synthetic.",
    lifespan=lifespan,
)


# ---------------------------------------------------------------- models

class Vehicle(BaseModel):
    id: str
    vendor: str = Field(description="Hardware vendor: voltaride, kinetik or ruota")
    vehicle_type: str = Field(description="e-scooter, e-bike or e-moped")
    lat: float
    lon: float
    battery_pct: float
    status: Status
    zone: str = Field(description="Zone id, or 'outside' when the vehicle is in no zone")
    last_seen: float = Field(description="Unix timestamp of the last telemetry point")
    affordances: list[Action] = Field(
        description="Actions that can be performed on this vehicle right now. "
                    "Depends on vendor capabilities AND current state.")


class VehicleList(BaseModel):
    total: int = Field(description="Vehicles matching the filters, before the limit")
    vehicles: list[Vehicle]


class TelemetryPoint(BaseModel):
    ts: float
    lat: float
    lon: float
    battery_pct: float
    status: Status


class ActionResult(BaseModel):
    vehicle_id: str
    action: Action
    ok: bool
    vehicle: Vehicle


class Zone(BaseModel):
    id: str
    name: str
    lat: float
    lon: float
    radius_m: int
    vehicles: int
    available: int


class FleetStats(BaseModel):
    vehicles_total: int
    by_status: dict[str, int]
    by_vendor: dict[str, int]
    rides_in_progress: int
    telemetry_points_per_minute: int = Field(
        description="Sum of the configured telemetry rates of all vehicles (2-100 per vehicle per minute)")
    average_battery_pct: float
    note: str = "Synthetic data generated by fleet-sim."


class VendorInfo(BaseModel):
    id: str
    vehicle_type: str
    capabilities: list[Action]
    legacy_format: str
    vehicles: int


def _get(vehicle_id: str) -> _Vehicle:
    v = FLEET.get(vehicle_id)
    if not v:
        raise HTTPException(404, f"Vehicle {vehicle_id} not found")
    return v


# ---------------------------------------------------------------- normalized API

@app.get("/vehicles", response_model=VehicleList, tags=["fleet"], operation_id="list_vehicles",
         summary="Find vehicles",
         description="Search the fleet. Combine filters freely. Use near_lat/near_lon/radius_m to find "
                     "vehicles around a point; results are then sorted by distance.")
def list_vehicles(
    status: Optional[Status] = Query(None, description="Filter by status"),
    vendor: Optional[str] = Query(None, description="voltaride, kinetik or ruota"),
    zone: Optional[str] = Query(None, description="Zone id, see list_zones"),
    min_battery: Optional[float] = Query(None, ge=0, le=100, description="Minimum battery percentage"),
    affordance: Optional[Action] = Query(None, description="Only vehicles that currently afford this action"),
    near_lat: Optional[float] = Query(None, description="Latitude of the search point"),
    near_lon: Optional[float] = Query(None, description="Longitude of the search point"),
    radius_m: int = Query(500, ge=10, le=10000, description="Search radius in metres (with near_lat/near_lon)"),
    limit: int = Query(20, ge=1, le=100),
):
    items = [v.view() for v in FLEET.values()]
    if status:
        items = [v for v in items if v.status == status]
    if vendor:
        items = [v for v in items if v.vendor == vendor]
    if zone:
        items = [v for v in items if v.zone == zone]
    if min_battery is not None:
        items = [v for v in items if v.battery_pct >= min_battery]
    if affordance:
        items = [v for v in items if affordance in v.affordances]
    if near_lat is not None and near_lon is not None:
        dist = {v.id: haversine_m(near_lat, near_lon, v.lat, v.lon) for v in items}
        items = sorted((v for v in items if dist[v.id] <= radius_m), key=lambda v: dist[v.id])
    return VehicleList(total=len(items), vehicles=items[:limit])


@app.get("/vehicles/{vehicle_id}", response_model=Vehicle, tags=["fleet"], operation_id="get_vehicle",
         summary="Get one vehicle", description="Current state of a vehicle, including what it affords now.")
def get_vehicle(vehicle_id: str = Path(description="Vehicle id, e.g. VOL-00012")):
    return _get(vehicle_id).view()


@app.get("/vehicles/{vehicle_id}/telemetry", response_model=list[TelemetryPoint], tags=["fleet"],
         operation_id="get_vehicle_telemetry", summary="Recent telemetry of a vehicle",
         description="Last telemetry points (newest last), up to 30.")
def get_telemetry(vehicle_id: str = Path(description="Vehicle id"), limit: int = Query(10, ge=1, le=30)):
    return list(_get(vehicle_id).trail)[-limit:]


@app.post("/vehicles/{vehicle_id}/actions/{action}", response_model=ActionResult, tags=["fleet"],
          operation_id="perform_vehicle_action", summary="Perform an action on a vehicle",
          description="Only actions listed in the vehicle's affordances are accepted; anything else "
                      "returns 409 with the actions that are currently possible.")
def perform_action(vehicle_id: str = Path(description="Vehicle id"),
                   action: Action = Path(description="unlock, lock, ring or open_trunk")):
    v = _get(vehicle_id)
    possible = v.affordances()
    if action not in possible:
        raise HTTPException(409, {"error": f"{vehicle_id} does not afford '{action}' right now",
                                  "status": v.status, "affordances": possible})
    if action == "unlock":
        v.status = "in_ride"
    elif action == "lock":
        v.status = "available"
        v._refresh_battery_status()
    v._record()
    return ActionResult(vehicle_id=vehicle_id, action=action, ok=True, vehicle=v.view())


@app.get("/zones", response_model=list[Zone], tags=["fleet"], operation_id="list_zones",
         summary="Operating zones", description="Zones of the service area with vehicle counts.")
def list_zones():
    views = [v.view() for v in FLEET.values()]
    return [Zone(id=zid, name=z["name"], lat=z["lat"], lon=z["lon"], radius_m=z["radius_m"],
                 vehicles=sum(1 for v in views if v.zone == zid),
                 available=sum(1 for v in views if v.zone == zid and v.status == "available"))
            for zid, z in ZONES.items()]


@app.get("/stats", response_model=FleetStats, tags=["fleet"], operation_id="get_fleet_stats",
         summary="Fleet overview", description="Counts by status and vendor, rides in progress, "
                                                "telemetry throughput and average battery.")
def get_stats():
    views = [v.view() for v in FLEET.values()]
    by_status: dict[str, int] = {}
    by_vendor: dict[str, int] = {}
    for v in views:
        by_status[v.status] = by_status.get(v.status, 0) + 1
        by_vendor[v.vendor] = by_vendor.get(v.vendor, 0) + 1
    return FleetStats(
        vehicles_total=len(views), by_status=by_status, by_vendor=by_vendor,
        rides_in_progress=by_status.get("in_ride", 0),
        telemetry_points_per_minute=sum(v.rate_per_min for v in FLEET.values()),
        average_battery_pct=round(sum(v.battery_pct for v in views) / max(len(views), 1), 1),
    )


@app.get("/vendors", response_model=list[VendorInfo], tags=["fleet"], operation_id="list_vendors",
         summary="Hardware vendors", description="Vendors behind the fleet, what their hardware can do "
                                                 "and which legacy format it speaks.")
def list_vendors():
    counts: dict[str, int] = {}
    for v in FLEET.values():
        counts[v.vendor] = counts.get(v.vendor, 0) + 1
    return [VendorInfo(id=k, vehicle_type=c["vehicle_type"], capabilities=c["capabilities"],
                       legacy_format=c["legacy_format"], vehicles=counts.get(k, 0))
            for k, c in VENDORS.items()]


# ---------------------------------------------------------------- legacy feeds (hidden by the gateway)

@app.get("/legacy/{vendor}/feed", tags=["legacy"], operation_id="legacy_feed",
         summary="Raw vendor feed", description="What the hardware actually sends, before normalization.")
def legacy_feed(vendor: str, limit: int = Query(5, ge=1, le=50)):
    if vendor not in VENDORS:
        raise HTTPException(404, "Unknown vendor")
    vs = [v for v in FLEET.values() if v.vendor == vendor][:limit]
    if vendor == "voltaride":
        st = {"available": 0, "low_battery": 0, "in_ride": 1, "maintenance": 2}
        return [{"imei": f"3542588{int(v.id.split('-')[1]):08d}", "lat": v.lat, "lng": v.lon,
                 "soc": round(v.battery / 100, 3), "st": st[v.status]} for v in vs]
    if vendor == "kinetik":
        lines = [f"{v.id};{v.lat:.6f};{v.lon:.6f};{int(30000 + v.battery * 120)};"
                 f"{0 if v.status == 'in_ride' else 1}" for v in vs]
        return PlainTextResponse("\n".join(lines))
    st = {"available": "IDLE", "low_battery": "IDLE", "in_ride": "RIDE", "maintenance": "SERVICE"}
    return [{"device": {"id": v.id}, "gps": {"la": v.lat, "lo": v.lon},
             "battery": {"pct": int(v.battery)}, "state": st[v.status]} for v in vs]


@app.get("/health", include_in_schema=False)
def health():
    return {"ok": True, "vehicles": len(FLEET)}
