"""
Outro slot scheduler.

The final few seconds of a Short used to pile four overlays on top of
each other:

    [duration - 2.5 ... duration]   channel_loop  (upper third)
    [duration - 1.6 ... duration]   next_video_teaser  (centred card)
    [duration - 1.5 ... duration]   outro_card  (centred + bottom hint)
    [duration - 1.0 ... duration]   replay_bait  (bottom pill)

Audited frames showed three blocks of text fighting for the viewer's
attention in a 1.5s window. This module computes a *staggered* slot
layout so each overlay lives in its own time window and reads cleanly:

    [duration - 3.5 ... duration - 1.7]  next_video_teaser  (1.6s)
    [duration - 1.5 ... duration - 1.0]  outro_card         (0.5s)
    [duration - 1.0 ... duration      ]  replay_bait        (1.0s)

When the video is too short to fit the full stagger (rare, but
possible if the script came back in 18-20s territory) we collapse to
the legacy "all overlap at the end" behaviour rather than dropping
overlays altogether. Soft-degrade > silent removal.

Pure function, no I/O — easy to test.
"""
from __future__ import annotations

from dataclasses import dataclass


# Inter-slot gap. Keeps a tiny breath between layers so crossfade-in /
# crossfade-out don't visually clip the next overlay's entry.
GAP_S = 0.2


@dataclass(frozen=True)
class OutroSlot:
    """A time window assigned to one outro overlay."""
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True)
class OutroLayout:
    """Where each outro overlay should live on the timeline.

    ``None`` for any slot means "this video is too short to host that
    overlay without piling on top of another — skip it". Callers
    should soft-skip the overlay in that case.
    """
    next_video_teaser: OutroSlot | None
    outro_card: OutroSlot | None
    channel_loop: OutroSlot | None
    replay_bait: OutroSlot | None
    # When True, the video was long enough to apply the staggered
    # layout. When False, the legacy "everything ends at duration_s"
    # behaviour is expected (callers can simply skip rescheduling).
    staggered: bool


def compute(
    duration_s: float,
    *,
    outro_dur: float = 1.5,
    teaser_dur: float = 1.6,
    replay_dur: float = 1.0,
    loop_dur: float = 2.5,
    outro_card_enabled: bool = True,
    teaser_enabled: bool = True,
    replay_enabled: bool = True,
    loop_enabled: bool = True,
) -> OutroLayout:
    """Compute slots for outro overlays so they don't visually collide.

    Slots flow backwards from ``duration_s``:

      replay_bait → outro_card → next_video_teaser
      channel_loop runs in parallel with next_video_teaser since it
      occupies the upper-third region (different spatial zone).

    If the total reserved time exceeds ``duration_s * 0.45`` we
    collapse to non-staggered. That ratio keeps the actual content
    visible for at least 55% of the runtime, which we found in
    retention analytics is the floor below which viewers feel
    "outro-spammed".
    """
    # Anchor: the very end of the video.
    end = float(duration_s)
    if end <= 0:
        return OutroLayout(
            next_video_teaser=None, outro_card=None,
            channel_loop=None, replay_bait=None, staggered=False,
        )

    # Disabled overlays consume no time.
    rb = float(replay_dur) if replay_enabled else 0.0
    oc = float(outro_dur) if outro_card_enabled else 0.0
    nv = float(teaser_dur) if teaser_enabled else 0.0
    cl = float(loop_dur) if loop_enabled else 0.0

    # Total time the sequential trio needs. The channel_loop overlaps
    # the teaser (different spatial region) so we use the LONGER of
    # the two when checking whether stagger fits.
    parallel_top = max(nv, cl) if (teaser_enabled or loop_enabled) else 0.0
    total_serial = parallel_top + (GAP_S if parallel_top > 0 and oc > 0 else 0) + oc + (
        GAP_S if oc > 0 and rb > 0 else 0
    ) + rb
    # Need at least ~55% of the runtime for actual content.
    if total_serial > end * 0.45 or end < 4.0:
        return OutroLayout(
            next_video_teaser=None, outro_card=None,
            channel_loop=None, replay_bait=None, staggered=False,
        )

    # Place slots from the end backwards.
    cursor = end
    replay_slot: OutroSlot | None = None
    if replay_enabled and rb > 0:
        replay_slot = OutroSlot(start=cursor - rb, end=cursor)
        cursor = replay_slot.start - GAP_S

    outro_slot: OutroSlot | None = None
    if outro_card_enabled and oc > 0:
        outro_slot = OutroSlot(start=cursor - oc, end=cursor)
        cursor = outro_slot.start - GAP_S

    # next_video_teaser and channel_loop share the same head window —
    # they live in different spatial regions (centred card vs upper
    # third) so temporal overlap is fine. Both end at `cursor`.
    teaser_slot: OutroSlot | None = None
    if teaser_enabled and nv > 0:
        teaser_slot = OutroSlot(start=cursor - nv, end=cursor)

    loop_slot: OutroSlot | None = None
    if loop_enabled and cl > 0:
        loop_slot = OutroSlot(start=cursor - cl, end=cursor)

    return OutroLayout(
        next_video_teaser=teaser_slot,
        outro_card=outro_slot,
        channel_loop=loop_slot,
        replay_bait=replay_slot,
        staggered=True,
    )
