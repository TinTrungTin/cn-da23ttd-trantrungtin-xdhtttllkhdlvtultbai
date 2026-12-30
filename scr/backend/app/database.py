
import os
from datetime import datetime, timezone

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Text,
    DateTime,
    ForeignKey,
    Double,
    UniqueConstraint,
    JSON,
)

from sqlalchemy.orm import declarative_base, sessionmaker
from dotenv import load_dotenv
from .settings import read_settings

if os.getenv("APP_ENV") not in ("production", "staging"):
    load_dotenv()

URL, origins, production = read_settings(os.environ)

def connection_options(url, hosted):
    options = {"charset": "utf8mb4", "connect_timeout": 8}
    ca = os.getenv("MYSQL_SSL_CA")
    if ca or (hosted and url.host not in {"localhost", "127.0.0.1", "::1"}):
        import ssl
        options["ssl"] = ssl.create_default_context(cafile=ca or None)
    return options


engine = create_engine(
    URL,
    pool_pre_ping=True,
    hide_parameters=True,
    connect_args=connection_options(URL, production)
)

SessionLocal = sessionmaker(bind=engine)

Base = declarative_base()


# BANG TAI KHOAN NGUOI DUNG
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)

    full_name = Column(String(100), nullable=False)

    email = Column(String(255), unique=True, nullable=False, index=True)

    password_hash = Column(String(255), nullable=False)

    created_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )


# BANG LICH TRINH DA LUU
class SavedTrip(Base):
    __tablename__ = "saved_trips"

    id = Column(Integer, primary_key=True, autoincrement=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id", name="fk_saved_trips_user", ondelete="RESTRICT", onupdate="RESTRICT"),
        nullable=True,  # Legacy trips remain invisible until ownership is established.
        index=True,
    )

    destination = Column(Text, nullable=False)

    payload = Column(Text, nullable=False)

    created_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

# BANG DIA DIEM DA XAC MINH
class VerifiedLocation(Base):
    __tablename__ = "verified_locations"

    __table_args__ = (
        UniqueConstraint(
            "normalized_name",
            "destination",
            name="uq_verified_location"
        ),
    )

    id = Column(
        Integer,
        primary_key=True,
        autoincrement=True
    )

    name = Column(String(255), nullable=False)

    normalized_name = Column(
        String(255),
        nullable=False,
        index=True
    )

    destination = Column(
        String(150),
        nullable=False,
        index=True
    )

    category = Column(String(50), nullable=False)

    latitude = Column(Double, nullable=False)

    longitude = Column(Double, nullable=False)

    source = Column(String(255), nullable=False)

    address = Column(String(500), nullable=True)

    preferences = Column(String(255), nullable=True)

    created_at = Column(
        DateTime,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None)
    )
class VerifiedLocationCheck(Base):
    """OSM evidence for automatically maintained catalogue entries."""

    __tablename__ = "verified_location_checks"

    location_id = Column(Integer, ForeignKey("verified_locations.id"), primary_key=True)
    source_object_id = Column(String(40), unique=True, nullable=False)
    source_tags = Column(JSON, nullable=False)
    verified_at = Column(DateTime, nullable=False)


# Khoi tao cac bang
def init_db():
    Base.metadata.create_all(bind=engine)
