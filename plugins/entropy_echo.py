"""Delayed snapshot transfer, CV decay, and bounded gate erosion."""

from __future__ import annotations

from fractions import Fraction
from math import isfinite
from random import Random
from typing import Mapping

from tape import TapeSnapshot, VoiceInterval

from py_seq.plugin_api import (
    PluginAction,
    PluginActionKind,
    PluginActionRejected,
    PluginBase,
    PluginDefinition,
    PluginDescriptor,
    PluginError,
    ErodeGateOperation,
    PluginFeedbackItem,
    PluginOperationResult,
    PluginOperationStatus,
    TransferEchoOperation,
)
from py_seq.recording_commands import parse_musical_length


class EntropyEchoPlugin(PluginBase):
    descriptor = PluginDescriptor(
        "entropy_echo",
        "Entropy Echo",
        "Transfer a delayed snapshot and progressively decay its effective velocity.",
        "0.1",
        1,
        {
            "source_channel": 0,
            "destination_channel": 1,
            "retention": 0.85,
            "velocity_floor": 1,
            "delay": "1/8",
            "erosion_rate": 0.12,
            "subdivision": "1/16",
            "random_seed": None,
            "cv_enabled": True,
            "erosion_enabled": False,
            "frozen": False,
        },
        (
            PluginAction("transfer_replace", "REPLACE ECHO", PluginActionKind.ACTION),
            PluginAction("toggle_cv", "CV", PluginActionKind.TOGGLE),
            PluginAction("toggle_erosion", "EROSION", PluginActionKind.TOGGLE),
            PluginAction("toggle_freeze", "FREEZE", PluginActionKind.TOGGLE),
            PluginAction("restore_dynamics", "RESTORE", PluginActionKind.ACTION),
            PluginAction("capture_baseline", "CAPTURE BASELINE", PluginActionKind.ACTION),
        ),
        {
            "F1": "transfer_replace",
            "F2": "toggle_cv",
            "F3": "toggle_erosion",
            "F4": "toggle_freeze",
            "F5": "restore_dynamics",
            "F6": "capture_baseline",
        },
    )

    def __init__(self) -> None:
        self._counts: dict[int, tuple[VoiceInterval, int]] = {}
        self._transfers: set[int] = set()
        self._erosions: set[int] = set()
        self._baseline: int | None = None
        self._retained: int | None = None
        self._epoch = 0
        self._credit = Fraction(0)
        self._erosion_status: str | None = None
        self._rng = Random()
        self._rate = Fraction(0)
        self._subdivision = 1

    def validate_config(self, config: Mapping[str, object]) -> dict[str, object]:
        values = super().validate_config({
            key: value for key, value in config.items() if key != "random_seed"
        })
        seed = config.get("random_seed")
        if seed is not None and type(seed) is not int:
            raise PluginError("random_seed must be an integer or null")
        values["random_seed"] = seed
        source = values["source_channel"]
        destination = values["destination_channel"]
        count = self.context.channel_count if hasattr(self, "context") else None
        for key in ("source_channel", "destination_channel"):
            value = values[key]
            if type(value) is not int or not 0 <= value < 4:
                raise PluginError(f"{key} must be a channel index between 0 and 3")
            if count is not None and value >= count:
                raise PluginError(f"{key} is not available in this session")
        if source == destination:
            raise PluginError("source and destination channels must differ")
        retention = values["retention"]
        if type(retention) is not float or not isfinite(retention) or not 0 <= retention <= 1:
            raise PluginError("retention must be a finite number between 0 and 1")
        floor = values["velocity_floor"]
        if type(floor) is not int or not 1 <= floor <= 127:
            raise PluginError("velocity_floor must be an integer between 1 and 127")
        delay = values["delay"]
        if not isinstance(delay, str):
            raise PluginError("delay must be a musical duration")
        try:
            ticks = parse_musical_length(delay)
        except ValueError as error:
            raise PluginError(f"invalid delay: {error}") from error
        if ticks < 1:
            raise PluginError("delay must be greater than zero")
        rate = values["erosion_rate"]
        if type(rate) is not float or not isfinite(rate) or not 0 <= rate <= 1:
            raise PluginError("erosion_rate must be a finite number between 0 and 1")
        subdivision = values["subdivision"]
        if not isinstance(subdivision, str):
            raise PluginError("subdivision must be a musical duration")
        try:
            ticks = parse_musical_length(subdivision)
        except ValueError as error:
            raise PluginError(f"invalid subdivision: {error}") from error
        if ticks < 1:
            raise PluginError("subdivision must be greater than zero")
        return values

    def configure(self, config: Mapping[str, object]) -> None:
        super().configure(config)
        rate = config["erosion_rate"]
        subdivision = config["subdivision"]
        seed = config["random_seed"]
        if type(rate) is not float or not isinstance(subdivision, str) or (
            seed is not None and type(seed) is not int
        ):
            raise PluginError("invalid erosion configuration")
        self._rate = Fraction(str(rate))
        self._subdivision = parse_musical_length(subdivision)
        self._rng = Random(seed)

    def enable(self) -> None:
        # Disabled plugins do not observe tape edits.
        self._counts.clear()
        self._transfers.clear()
        self._erosions.clear()
        self._baseline = None
        self._retained = None
        self._credit = Fraction(0)
        self._epoch = 0
        self._erosion_status = None

    def on_recurrence(self, channel: int, interval: VoiceInterval, tick: int) -> None:
        del tick
        if (
            channel != self.config["destination_channel"]
            or not self.config["cv_enabled"]
            or self.config["frozen"]
        ):
            return
        previous = self._counts.get(interval.id)
        exponent = previous[1] + 1 if previous is not None and previous[0] is interval else 0
        self._counts[interval.id] = (interval, exponent)

    def transform_velocity(
        self, velocity: int, channel: int, interval: VoiceInterval | None
    ) -> int:
        if (
            channel != self.config["destination_channel"]
            or interval is None
            or not self.config["cv_enabled"]
        ):
            return velocity
        previous = self._counts.get(interval.id)
        exponent = previous[1] if previous is not None and previous[0] is interval else 0
        retention = self.config["retention"]
        floor = self.config["velocity_floor"]
        if type(retention) is not float or type(floor) is not int:
            raise PluginError("invalid decay configuration")
        return min(127, max(1, floor, round(velocity * retention ** exponent)))

    def traversal_channels(self) -> tuple[int, ...]:
        destination = self.config["destination_channel"]
        if type(destination) is not int:
            raise PluginError("invalid destination channel")
        if self.config["erosion_enabled"] and not self.config["frozen"]:
            return (destination,)
        return ()

    def on_traversal(self, channel: int, tick: int) -> None:
        del tick
        state = self.context.tape_state(channel)
        if not state.editable:
            self._erosion_status = "PAUSED: recording"
            return
        snapshot = state.snapshot
        candidates = self._candidate_ranges(snapshot)
        if candidates is None:
            self._erosion_status = "UNAVAILABLE: work limit"
            return
        occupied = sum(interval.duration for interval in snapshot.intervals)
        self._epoch += 1
        self._credit = min(Fraction(occupied), self._credit + self._rate * occupied)
        if not occupied:
            self._erosion_status = "EMPTY"
            return
        budget = min(occupied, self._credit.numerator // self._credit.denominator)
        self._rng.shuffle(candidates)
        chosen: list[tuple[int, int]] = []
        remaining = budget
        for start, duration in candidates:
            if duration <= remaining:
                chosen.append((start, duration))
                remaining -= duration
                if len(chosen) == 256:
                    break
        if not chosen:
            self._erosion_status = "ACCUMULATING"
            return
        merged: list[tuple[int, int]] = []
        for start, duration in sorted(chosen):
            if merged and merged[-1][0] + merged[-1][1] == start:
                previous_start, previous_duration = merged[-1]
                merged[-1] = (previous_start, previous_duration + duration)
            else:
                merged.append((start, duration))
        request_id = self.context.request_operation(
            ErodeGateOperation(channel, state.revision, tuple(merged), budget)
        )
        self._erosions.add(request_id)
        self._erosion_status = "PENDING"

    def _candidate_ranges(self, snapshot: TapeSnapshot) -> list[tuple[int, int]] | None:
        if len(snapshot.intervals) > 4096:
            return None
        length = snapshot.length_ticks
        groups: dict[tuple[int, int], list[tuple[int, int]]] = {}
        count = 0
        for interval in snapshot.intervals:
            end = interval.start + interval.duration
            segments = [(interval.start, min(end, length))]
            if end > length:
                segments.append((0, end - length))
            for left, right in segments:
                first = left // self._subdivision
                last = (right - 1) // self._subdivision
                count += last - first + 1
                if count > 4096:
                    return None
                for cell in range(first, last + 1):
                    start = max(left, cell * self._subdivision)
                    stop = min(right, (cell + 1) * self._subdivision)
                    groups.setdefault((interval.id, cell), []).append((start, stop))
        candidates: list[tuple[int, int]] = []
        for parts in groups.values():
            group: list[tuple[int, int]] = []
            for start, end in sorted(parts):
                if group and group[-1][0] + group[-1][1] == start:
                    previous_start, duration = group[-1]
                    group[-1] = (previous_start, duration + end - start)
                else:
                    group.append((start, end - start))
            candidates.extend(group)
        return candidates

    def on_musical_change(
        self,
        channel: int,
        created_intervals: tuple[VoiceInterval, ...],
        changed_intervals: tuple[VoiceInterval, ...],
        removed_interval_ids: tuple[int, ...],
    ) -> None:
        if channel != self.config["destination_channel"]:
            return
        origin = self.context.change_request_id
        if origin not in self._transfers and origin not in self._erosions:
            self._baseline = None
            self._retained = None
            self._credit = Fraction(0)
            self._erosion_status = "BASELINE INVALID"
        for interval_id in removed_interval_ids:
            self._counts.pop(interval_id, None)
        for interval in (*created_intervals, *changed_intervals):
            previous = self._counts.get(interval.id)
            if previous is not None and previous[0] is not interval:
                del self._counts[interval.id]

    def on_action(self, action_id: str) -> None:
        if action_id == "transfer_replace":
            source = self.config["source_channel"]
            destination = self.config["destination_channel"]
            delay = self.config["delay"]
            if type(source) is not int or type(destination) is not int or not isinstance(delay, str):
                raise PluginError("invalid transfer configuration")
            request_id = self.context.request_operation(
                TransferEchoOperation(source, destination, parse_musical_length(delay))
            )
            self._transfers.add(request_id)
        elif action_id == "toggle_cv":
            self.config["cv_enabled"] = not self.config["cv_enabled"]
        elif action_id == "toggle_erosion":
            self.config["erosion_enabled"] = not self.config["erosion_enabled"]
            if not self.config["erosion_enabled"]:
                self._cancel_erosion()
        elif action_id == "toggle_freeze":
            self.config["frozen"] = not self.config["frozen"]
            if self.config["frozen"]:
                self._cancel_erosion()
        elif action_id == "restore_dynamics":
            self._counts.clear()
        elif action_id == "capture_baseline":
            self._capture_baseline()

    def _cancel_erosion(self) -> None:
        cancelled = self.context.cancel_pending_erosion()
        for request_id in cancelled:
            self._erosions.discard(request_id)
        if cancelled:
            self._erosion_status = "CANCELLED"

    def _capture_baseline(self) -> None:
        destination = self.config["destination_channel"]
        if type(destination) is not int:
            raise PluginError("invalid destination channel")
        state = self.context.tape_state(destination)
        occupied = sum(interval.duration for interval in state.snapshot.intervals)
        if not occupied:
            self._baseline = None
            self._retained = None
            raise PluginActionRejected("destination has no gate material to capture")
        self._baseline = self._retained = occupied
        self._credit = Fraction(0)
        self._epoch = 0
        self._erosion_status = None

    def on_operation_result(self, result: PluginOperationResult) -> None:
        if result.request_id in self._erosions:
            self._erosions.remove(result.request_id)
            if result.status is PluginOperationStatus.COMMITTED:
                removed = result.removed_ticks
                if type(removed) is not int or removed < 1 or removed > self._credit:
                    raise PluginError("erosion result has invalid removed duration")
                self._credit -= removed
                if self._retained is not None:
                    if removed > self._retained:
                        self._baseline = self._retained = None
                    else:
                        self._retained -= removed
                self._erosion_status = f"REMOVED {removed} TICKS"
            else:
                self._credit = Fraction(0)
                self._erosion_status = result.message
                if result.status is PluginOperationStatus.FAILED:
                    self._baseline = self._retained = None
            return
        if result.request_id not in self._transfers:
            return
        self._transfers.remove(result.request_id)
        if result.status is PluginOperationStatus.COMMITTED:
            self._counts.clear()
            self._capture_baseline()

    def control_state(self, action_id: str) -> tuple[str | None, bool | None]:
        if action_id == "toggle_cv":
            return None, bool(self.config["cv_enabled"])
        if action_id == "toggle_erosion":
            return None, bool(self.config["erosion_enabled"])
        if action_id == "toggle_freeze":
            return None, bool(self.config["frozen"])
        return None, None

    def feedback(self) -> tuple[PluginFeedbackItem, ...]:
        source = self.config["source_channel"]
        destination = self.config["destination_channel"]
        retention = self.config["retention"]
        rate = self.config["erosion_rate"]
        if type(source) is not int or type(destination) is not int or type(retention) is not float or type(rate) is not float:
            raise PluginError("invalid echo configuration")
        items = (
            PluginFeedbackItem(
                "Route", f"CH{source + 1} > CH{destination + 1}",
                compact=f"CH{source + 1}>CH{destination + 1}",
            ),
            PluginFeedbackItem("Delay", str(self.config["delay"]), compact=f"Delay:{self.config['delay']}"),
            PluginFeedbackItem(
                "CV", f"{retention:.0%}",
                "ON" if self.config["cv_enabled"] else "OFF",
                compact=f"CV:{retention:.0%}{'ON' if self.config['cv_enabled'] else 'OFF'}",
            ),
            PluginFeedbackItem(
                "Erosion", f"{rate:.0%}",
                "ON" if self.config["erosion_enabled"] else "OFF",
                compact=f"Erode:{rate:.0%}{'ON' if self.config['erosion_enabled'] else 'OFF'}",
            ),
            PluginFeedbackItem("Grid", str(self.config["subdivision"]), compact=f"Grid:{self.config['subdivision']}"),
            PluginFeedbackItem("Epoch", str(self._epoch), compact=f"Epoch:{self._epoch}"),
            PluginFeedbackItem(
                "Material",
                f"{self._retained / self._baseline:.0%} retained"
                if self._baseline and self._retained is not None else "unavailable",
                progress=self._retained / self._baseline
                if self._baseline and self._retained is not None and self._retained <= self._baseline else None,
                compact=f"Gate:{self._retained / self._baseline:.0%}"
                if self._baseline and self._retained is not None else "Gate:N/A",
            ),
            PluginFeedbackItem(
                "Evolution",
                "FROZEN" if self.config["frozen"] else
                "ACTIVE" if self.config["cv_enabled"] or self.config["erosion_enabled"] else "INACTIVE",
                compact="FROZEN" if self.config["frozen"] else
                "ACTIVE" if self.config["cv_enabled"] or self.config["erosion_enabled"] else "INACTIVE",
            ),
        )
        if self._erosion_status is not None:
            items += (PluginFeedbackItem("Erosion status", self._erosion_status),)
        return items


PLUGIN_DEFINITION = PluginDefinition(EntropyEchoPlugin.descriptor, EntropyEchoPlugin)
