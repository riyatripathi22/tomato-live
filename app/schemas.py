from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=72)
    role: Literal["customer", "restaurant", "rider"]
    # Required for restaurants: this is where riders pick up orders.
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def restaurant_needs_location(self):
        if self.role == "restaurant" and (self.lat is None or self.lng is None):
            raise ValueError("lat and lng are required for restaurants")
        return self


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    role: str


class TokenOut(BaseModel):
    token: str
    user: UserOut


OrderStatus = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class OrderItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    qty: int = Field(ge=1, le=50)
    price: int = Field(ge=0, le=100000)


class OrderCreateIn(BaseModel):
    restaurant_id: str
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    dropoff_lat: float = Field(ge=-90, le=90)
    dropoff_lng: float = Field(ge=-180, le=180)


class StatusIn(BaseModel):
    status: OrderStatus


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    total: int
    customer_id: str
    restaurant_id: str
    rider_id: str | None = None
    items: list
    dropoff_lat: float
    dropoff_lng: float
    paid: bool
    created_at: datetime


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class LocationOut(BaseModel):
    rider_id: str
    lat: float
    lng: float
    online: bool
    last_seen: float  # unix time in seconds


class NearbyRider(BaseModel):
    rider_id: str
    distance_km: float


class OfferItem(BaseModel):
    offer_id: str
    order_id: str


class OffersOut(BaseModel):
    offers: list[OfferItem]


class AcceptOut(BaseModel):
    offer_id: str
    order_id: str
    status: str