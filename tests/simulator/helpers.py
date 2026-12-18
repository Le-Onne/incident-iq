from statistics import mean

from simulator.models import IncidentDataset


def series(ds: IncidentDataset, series_id: str) -> list[float]:
    return [p.value for p in next(m for m in ds.metrics if m.id == series_id).points]


def before_after(ds: IncidentDataset, series_id: str, onset_minute: int, settle: int = 3):
    vals = series(ds, series_id)
    return mean(vals[: onset_minute - 5]), mean(vals[onset_minute + settle:])
