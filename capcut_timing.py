"""Monotonic wall-clock timings for one operation."""

from time import perf_counter


class Timings:
    def __init__(self):
        self.started = self.last = perf_counter()
        self.stages: dict[str, float] = {}

    def lap(self, stage: str) -> None:
        now = perf_counter()
        self.stages[stage] = self.stages.get(stage, 0.0) + now - self.last
        self.last = now

    def report(self) -> dict[str, float]:
        return {**{stage: round(elapsed, 4) for stage, elapsed in self.stages.items()},
                "total_s": round(perf_counter() - self.started, 4)}
