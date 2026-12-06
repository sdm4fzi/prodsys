"""Bridge to prodsys v1: its model in, its event table out.

    model, notes = to_model(psd)            # v1 ProductionSystemData -> Model
    sim = model.build(seed=1); sim.run(until=horizon)
    frame = to_frame(sim.log, psd)          # v2 log -> v1 event table (df_raw)

With both ends in place a consumer of v1 (analytics, replay, stored
results) does not see which core ran.
"""

from .events import COLUMNS, to_events, to_frame
from .translate import plan, replay, to_model, translate

__all__ = ["COLUMNS", "plan", "replay", "to_events", "to_frame", "to_model", "translate"]
