"""Test profiles: how much traffic, and for how long.

The assignment names 50,000 orders per day. That is 0.58 orders per second on
average. The peaks of 5 and 10 times the average are our assumption, not part of the
assignment.
"""

from dataclasses import dataclass, replace


# Describes a part of a test with constant load.
@dataclass(frozen=True)
class Stage:
    """Load that stays the same for a while.

    Attributes:
        name: Name in the report.
        seconds: Duration.
        orders_per_second: Average arrival rate of new orders.
        riders: Online riders. Each sends a location every 5 seconds.
        streams: Customers who follow a delivery that is already on its way. The
            customer of every new order opens another stream.
    """

    name: str
    seconds: float
    orders_per_second: float
    riders: int
    streams: int


# Describes a complete test.
@dataclass(frozen=True)
class Profile:
    """Stages and the behaviour of the people who take part.

    Real deliveries take about half an hour. All durations of the lifecycle are
    shortened here, so that complete deliveries fit into a short test. This changes
    how many orders are on their way at once, but not how many requests an order
    causes.

    Attributes:
        description: What the profile is for.
        stages: Parts of the test, one after another.
        warm_up_seconds: Time before the first stage with its load. It is not part
            of the results.
        drain_seconds: Longest wait for open orders after the last stage.
        restaurants: Number of restaurants.
        customers: Number of customers.
        rider_capacity: Most orders per rider at once.
        ping_seconds: Time between two locations of a rider. A rider with room for
            another order also asks for offers, each time after the location.
        preparation_seconds: From ACCEPTED to READY, shortest and longest.
        answer_seconds: How long a rider thinks about an offer.
        pickup_seconds: From the acceptance to PICKED_UP.
        delivery_seconds: From PICKED_UP to DELIVERED.
        ignored_offers: Share of offers that a rider does not answer in time.
        repeated_requests: Share of orders, payments and acceptances that are sent
            twice, as after a lost answer.
        reconnects_per_minute: How often a customer loses and reopens a stream.
        foreign_requests: Share of orders that a stranger tries to look at.
        attempts: How often an app sends a request before it gives up.
        is_stress: Whether the test stops at the first sign of overload.
        allow_overload: Whether there may be more orders than riders can carry.
    """

    description: str
    stages: tuple[Stage, ...]
    warm_up_seconds: float = 10
    drain_seconds: float = 60
    restaurants: int = 100
    customers: int = 2000
    rider_capacity: int = 3
    ping_seconds: float = 5
    preparation_seconds: tuple[float, float] = (3, 6)
    answer_seconds: tuple[float, float] = (0.5, 3)
    pickup_seconds: tuple[float, float] = (4, 8)
    delivery_seconds: tuple[float, float] = (8, 15)
    ignored_offers: float = 0.1
    repeated_requests: float = 0.05
    reconnects_per_minute: float = 0.2
    foreign_requests: float = 0.05
    attempts: int = 4
    is_stress: bool = False
    allow_overload: bool = False

    # Finds the largest load.
    @property
    def peak(self) -> Stage:
        """Return the largest value of each kind of load as one stage."""
        return Stage(
            "peak",
            sum(stage.seconds for stage in self.stages),
            max(stage.orders_per_second for stage in self.stages),
            max(stage.riders for stage in self.stages),
            max(stage.streams for stage in self.stages),
        )

    # Estimates how many places the riders need.
    @property
    def needed_places(self) -> float:
        """Return how many orders are carried at once, on average, at the peak.

        This is Little's law: arrivals per second times the time in the system.
        """
        busy_seconds = (sum(self.pickup_seconds) + sum(self.delivery_seconds)) / 2
        return self.peak.orders_per_second * busy_seconds + self.peak.streams

    # Changes other values.
    def replace(self, **changes: object) -> "Profile":
        """Return a copy with other values.

        Args:
            **changes: Names and new values of attributes.
        """
        return replace(self, **changes)

    # Changes the load of all stages.
    def adjusted(
        self,
        *,
        seconds: float | None = None,
        orders_per_second: float | None = None,
        riders: int | None = None,
        streams: int | None = None,
    ) -> "Profile":
        """Return a profile whose peak has the given values.

        Stages keep their proportions. A spike stays a spike.

        Args:
            seconds: New duration of all stages together.
            orders_per_second: New largest arrival rate.
            riders: New largest number of riders.
            streams: New largest number of streams.
        """
        peak = self.peak

        # Scales one value.
        def scale(value: float, highest: float, wanted: float | None) -> float:
            """Return the value in proportion to the wanted peak.

            Args:
                value: Value of a stage.
                highest: Largest value of all stages.
                wanted: New largest value, or None to change nothing.
            """
            if wanted is None:
                return value
            return value * wanted / highest if highest else wanted

        return replace(
            self,
            stages=tuple(
                Stage(
                    stage.name,
                    scale(stage.seconds, peak.seconds, seconds),
                    scale(
                        stage.orders_per_second,
                        peak.orders_per_second,
                        orders_per_second,
                    ),
                    round(scale(stage.riders, peak.riders, riders)),
                    round(scale(stage.streams, peak.streams, streams)),
                )
                for stage in self.stages
            ),
        )


PROFILES = {
    "smoke": Profile(
        "Checks the harness itself with little load",
        (Stage("smoke", 20, 0.6, 30, 10),),
        warm_up_seconds=3,
        restaurants=10,
        customers=100,
    ),
    "expected": Profile(
        "Average load of 50,000 orders per day",
        (Stage("expected", 100, 0.6, 100, 50),),
    ),
    "peak": Profile(
        "5 times the average",
        (Stage("peak", 60, 3, 500, 100),),
    ),
    "heavy": Profile(
        "10 times the average",
        (Stage("heavy", 60, 6, 2000, 500),),
    ),
    "spike": Profile(
        "A sudden rush and the recovery from it",
        (
            Stage("before", 20, 0.6, 500, 100),
            Stage("spike", 20, 12, 500, 100),
            Stage("after", 40, 0.6, 500, 100),
        ),
    ),
    "stress": Profile(
        "More and more load until something gives way",
        tuple(
            Stage(f"step {step}", 15, 3 * step, 500 * step, 125 * step)
            for step in range(1, 13)
        ),
        restaurants=200,
        customers=5000,
        is_stress=True,
        allow_overload=True,
    ),
    "soak": Profile(
        "Steady load for a longer time, compared third by third",
        tuple(Stage(f"third {number}", 100, 3, 500, 200) for number in range(1, 4)),
    ),
}
