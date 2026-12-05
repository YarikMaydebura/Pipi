"""GREETING: name -> free-time interest -> feeling about reading, stored in memory.

Scripted structure, LLM wording (prompts/greeting.txt). Ends when memory has all three, after
``session.greeting_max_turns`` answers, after ``session.greeting_max_s`` (an exchange in
progress is finished first, ``session.turn_grace_s``), or when the participant stays silent
(one re-prompt first) -> FOCUS.

Handing over to the reading (Dec 3 test). Pipi used to stop dead and FOCUS opened with its
fixed "Okay, time to read!", so a greeting that ended on a question left it hanging ("Do you
want to skip the reading today?" -> straight into the reading). One generated sentence now
closes the greeting first: it settles whatever was just said and leads into the reading.
"""

from __future__ import annotations

from pipi_brain.phases.context import Next, PhaseContext
from pipi_brain.phases.conversation import Heard, listen, reply
from pipi_brain.privacy import guess_name

# Without the LLM (network down, offline session) the greeting still follows its structure:
# after the name ask for the free time, then for the reading, then start reading.
FALLBACK_STEPS = ("greeting_fallback_hobby", "greeting_fallback_feeling", "greeting_fallback_done")

HANDOVER_EVENT = "<event: the greeting is over; the reading starts right now>"
HANDOVER_INSTRUCTION = (
    "Close the greeting in ONE short sentence that leads into the reading. If you just asked "
    "them something, settle it yourself in that same sentence. Do NOT ask a question: nobody "
    "will answer it. Do NOT offer to skip, shorten, delay or swap the reading: it starts now, "
    "whatever they said about it."
)


async def run(ctx: PhaseContext) -> Next:
    await ctx.say_line("greeting_ask_name", expression="happy")
    timer = ctx.countdown("greeting", ctx.session.greeting_max_s)
    # Time up mid-exchange: the participant is heard out and answered first (turn_grace_s).
    finished = await ctx.until(timer, lambda: _talk(ctx), grace_s=ctx.session.turn_grace_s)
    await _hand_over(ctx)
    return Next("FOCUS", "auto" if finished else "timer")


async def _hand_over(ctx: PhaseContext) -> None:
    """The sentence between the greeting and FOCUS's fixed "Okay, time to read!" line."""
    await reply(
        ctx,
        HANDOVER_EVENT,
        fallback_line="greeting_handover",
        extra_instruction=HANDOVER_INSTRUCTION,
    )


async def _talk(ctx: PhaseContext) -> bool:
    silence_s = ctx.app.timers.silence_reprompt_s
    for turn_no in range(ctx.session.greeting_max_turns):
        heard = await listen(ctx, silence_s=silence_s, reprompt=True)
        if not isinstance(heard, Heard):
            return True  # silent or not understood twice: start reading anyway
        step = FALLBACK_STEPS[min(turn_no, len(FALLBACK_STEPS) - 1)]
        await reply(ctx, heard.text, heard=heard, fallback_line=step)
        if ctx.state.memory.name is None:
            # The LLM did not pick the name out (e.g. it is down): still keep it out of the
            # log. Used for redaction only, never for Pipi's memory (privacy.py).
            ctx.events.logger.redact_name(guess_name(heard.text, first_answer=turn_no == 0))
        if ctx.state.memory.greeting_complete:
            return True
        if ctx.state.last_reply_fallback and step == FALLBACK_STEPS[-1]:
            return True  # the scripted questions are done: start reading
    return True
