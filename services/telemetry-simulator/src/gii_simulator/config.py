"""Environment-based configuration. Every variable is prefixed with GII_SIM_."""

from ipaddress import IPv4Network

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import Customer

BMC_SUBNET = IPv4Network("10.10.0.0/24")
SPARE_SUBNET = IPv4Network("10.20.0.0/24")
# .1 to .10 are left free for the gateway and other network services.
FIRST_HOST = 11


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GII_SIM_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(9500, ge=1, le=65535)
    # Address Prometheus should use to reach this service, returned by /sd/*.
    advertised_address: str = "telemetry-simulator:9500"

    node_count: int = Field(16, ge=1, le=64)
    gpus_per_node: int = Field(8, ge=1, le=16)
    seed: int = 42
    # Simulated tenants as "Name:nodes:subnet", assigned to nodes in order. Subnet is optional.
    customers: str = (
        "Frontier AI Lab:6:10.20.1.0/24,"
        "Hyperscale Cloud:6:10.20.2.0/24,"
        "Falcon Systems:4:10.20.3.0/24"
    )
    tick_seconds: float = Field(1.0, gt=0, le=5)

    # Without a token, every state-changing endpoint is disabled (fails closed).
    control_token: SecretStr | None = None
    log_level: str = "INFO"

    @field_validator("customers")
    @classmethod
    def _check_customers(cls, value: str) -> str:
        parse_customers(value)
        return value


def parse_customers(text: str) -> list[Customer]:
    """Parse "Name:nodes" or "Name:nodes:subnet". Raises ValueError with a fix-it message."""
    result: list[Customer] = []
    for number, item in enumerate(filter(None, (part.strip() for part in text.split(","))), 1):
        name, count, *rest = (piece.strip() for piece in [*item.split(":"), ""])
        if not name or not count.isdigit() or int(count) < 1 or len(rest) > 2:
            raise ValueError(f"'{item}' should look like 'Customer Name:4:10.20.1.0/24'")
        try:
            subnet = IPv4Network(rest[0] or f"10.20.{number}.0/24")
        except ValueError as e:
            raise ValueError(f"{name}: {e}. A /24 starts at .0, like 10.20.1.0/24") from e
        if not subnet.is_private:
            raise ValueError(f"{name}: {subnet} is not a private range")
        # Servers start at .11, so the last one sits at .10 + count, below the broadcast address.
        if FIRST_HOST + int(count) > subnet.num_addresses - 1:
            raise ValueError(f"{name}: {subnet} is too small for {count} servers")
        result.append(Customer(name, int(count), subnet))
    if len({c.name for c in result}) != len(result):
        raise ValueError("each customer may appear only once")
    taken = [("the BMC network", BMC_SUBNET), ("spare servers", SPARE_SUBNET)]
    for customer in result:
        for other, network in taken:
            if customer.subnet.overlaps(network):
                raise ValueError(f"{customer.name}: {customer.subnet} overlaps {other} ({network})")
        taken.append((customer.name, customer.subnet))
    return result
