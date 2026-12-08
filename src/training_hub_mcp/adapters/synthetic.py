"""Deterministic offline data for deployment and client acceptance tests."""

from garminconnect.exceptions import GarminConnectNotFoundError

from training_hub_mcp.adapters.garmin import GarminReads

DAY = "2000-01-02"


class SyntheticGarmin(GarminReads):
    def get_scheduled_workouts_by_period(self, start: str, end: str) -> object:
        if not start <= DAY <= end:
            return []
        return [
            {
                "calendarDate": DAY,
                "workoutScheduleId": 12,
                "workout": {
                    "workoutId": 4,
                    "workoutName": "Example workout",
                    "sportType": {"sportTypeKey": "running"},
                },
            }
        ]

    def get_stats(self, day: str) -> object:
        return {
            "activeKilocalories": 125,
            "restingHeartRate": 60,
            "bodyBatteryHighestValue": 80,
            "bodyBatteryLowestValue": 30,
        }

    def get_sleep_data(self, day: str) -> object:
        return {"dailySleepDTO": {"sleepTimeSeconds": 27000}}

    def get_hrv_data(self, day: str) -> object:
        return {"hrvSummary": {"lastNightAvg": 50}}

    def get_activities_by_date(self, start: str, end: str, sport: str | None) -> object:
        return (
            [self.get_activity("1")]
            if start <= DAY <= end and sport in (None, "strength_training")
            else []
        )

    def get_activity(self, activity_id: str) -> object:
        if activity_id != "1":
            raise GarminConnectNotFoundError()
        return {
            "activityId": 1,
            "activityType": {"typeKey": "strength_training"},
            "startTimeLocal": DAY + " 12:00:00",
            "duration": 1200,
        }

    def get_activity_exercise_sets(self, activity_id: str) -> object:
        return {
            "exerciseSets": [{"setType": "ACTIVE", "repetitions": 8, "duration": 30}]
        }

    def get_weight_snapshot(self, start: str, end: str) -> object:
        return {
            "dateWeightList": [{"calendarDate": DAY, "weight": 70000}]
            if start <= DAY <= end
            else []
        }
