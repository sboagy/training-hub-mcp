"""Garmin SDK transport for benchmark writes missing from its high-level API."""

from garminconnect import Garmin
from pydantic import JsonValue


class WorkoutGarmin(Garmin):
    def save_strength_benchmark(
        self, benchmark_id: int, body: dict[str, JsonValue]
    ) -> None:
        path = f"{self.garmin_connect_workout_service_url}/benchmarks"
        if benchmark_id:
            self.client.put("connectapi", f"{path}/{benchmark_id}", json=body, api=True)
        else:
            self.client.post("connectapi", path, json=body, api=True)

    def clear_strength_benchmark(self, benchmark_id: int) -> None:
        path = f"{self.garmin_connect_workout_service_url}/benchmarks/{benchmark_id}"
        self.client.delete("connectapi", path, api=True)
