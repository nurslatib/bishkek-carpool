import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class VehicleData(BaseModel):
    make_model: str = Field(min_length=2, max_length=100)
    color: str = Field(min_length=2, max_length=50)
    passenger_seats: int = Field(ge=1, le=8)

    @field_validator("make_model", "color")
    @classmethod
    def clean_text(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Value must contain at least two characters")
        return cleaned


class VehicleResponse(VehicleData):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
