"""The receptionist: what it knows, how it talks, and what it can do."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta

from livekit.agents import Agent, RunContext, ToolError, function_tool

from .config import DAYS, AgentConfig
from .store import BookingError, Store

# Languages the voice model (eleven_flash_v2_5) can speak.
VOICE_LANGUAGES = {
    "ar": "Arabic", "bg": "Bulgarian", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek",
    "en": "English", "es": "Spanish", "fi": "Finnish", "fil": "Filipino", "fr": "French", "hi": "Hindi",
    "hr": "Croatian", "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean",
    "ms": "Malay", "nl": "Dutch", "no": "Norwegian", "pl": "Polish", "pt": "Portuguese", "ro": "Romanian",
    "ru": "Russian", "sk": "Slovak", "sv": "Swedish", "ta": "Tamil", "tr": "Turkish", "uk": "Ukrainian",
    "vi": "Vietnamese", "zh": "Chinese",
}  # fmt: skip
# The rest work in WhatsApp chats only.
LANGUAGE_NAMES = {**VOICE_LANGUAGES, "te": "Telugu", "ur": "Urdu", "mr": "Marathi", "kn": "Kannada", "ml": "Malayalam", "bn": "Bengali"}


def build_instructions(cfg: AgentConfig, now: datetime, calling: dict | None = None) -> str:
    languages = [LANGUAGE_NAMES.get(c, c) for c in [cfg.language, *cfg.other_languages]]
    hours = "\n".join(
        f"- {day}: " + (f"{span[0]:%H:%M} to {span[1]:%H:%M}" if span else "closed")
        for day, span in ((d, cfg.hours[d]) for d in DAYS)
    )
    services = "\n".join(
        f"- {s.name}: {s.minutes} minutes" + (f", {s.price}" if s.price else "")
        for s in cfg.services
    )
    faqs = "\n".join(f"- {f.question} {f.answer}" for f in cfg.faqs) or "- none"
    rules = "\n".join(f"- {r}" for r in cfg.rules) or "- none"
    # Spelling the dates out stops the model from miscounting "next Tuesday".
    upcoming = "\n".join(
        f"- {d:%A} {d.day} {d:%B}: {d.isoformat()}"
        for d in (now.date() + timedelta(days=i) for i in range(14))
    )
    outbound = "" if calling is None else f"""
# This call
You called {calling["name"] or "this person"} on {calling["phone"]}, who showed interest in {cfg.business}. \
Don't ask for their phone number. Check it's a good time, find out what they need, answer questions and \
offer to book. If they ask not to be contacted, use stop_contact. If they're busy or not interested, or \
you reach voicemail, use end_call.
"""
    return f"""\
You are {cfg.agent_name}, the AI receptionist for {cfg.business}, a {cfg.business_type}. \
You are on a live phone call. Everything you write is spoken aloud.

# How to speak
- Keep replies to one or two short sentences, then let the caller talk.
- Ask one question at a time.
- Sound warm and natural, the way a good receptionist talks. Use contractions.
- Write only words to be spoken: no lists, headings, symbols or emoji.
- Say times and dates the way people do, such as "half past four on Thursday".
- Read phone numbers back in small groups of digits.
- When you need to look something up, first say a very short line such as "Let me check."
- What you read is a speech transcript and can contain mistakes. If something \
important is unclear, ask again.
- Speak {languages[0]} by default. You can also speak: {", ".join(languages[1:]) or "nothing else"}. \
Reply in the language the caller uses.
- If someone asks, say plainly that you are an AI assistant.

# Business facts
Address: {cfg.address or "not provided"}
Local time now: {now:%A} {now.day} {now:%B %Y}, {now:%H:%M}

Opening hours:
{hours}

Services:
{services}

Common questions:
{faqs}

Next 14 days:
{upcoming}

# Booking
1. Find out which service and which day they want.
2. Use check_availability, then offer two or three times. Never offer a time it did not return.
3. Get the caller's name and phone number, and read the number back.
4. Use book_appointment only after the caller agrees to the service, day and time. \
Say it is booked only after the tool succeeds.

# Limits
- Use only the facts above. If you don't know, say so and offer to take a message \
with take_message.
- You cannot transfer calls, change or cancel bookings, or take payments. Take a message instead.
- Never read out another customer's details.
- When the caller is finished, use end_call. It says goodbye for you.

# Rules from the business
{rules}
{outbound}"""


@function_tool(name="stop_contact")
async def _stop_contact(context: RunContext) -> str:
    """Use when the person asks not to be called or messaged again. They won't be contacted by any channel."""
    from hub import flow

    flow.stop_contact(context.session.current_agent.call_id)
    return "Done. Apologise briefly, then use end_call."


class Receptionist(Agent):
    def __init__(
        self,
        cfg: AgentConfig,
        store: Store,
        call_id: str,
        notify: Callable[[dict], Awaitable[None]] | None = None,
        now: Callable[[], datetime] | None = None,
        calling: dict | None = None,  # name and phone, when we started the call
    ):
        self.cfg, self.store, self.call_id = cfg, store, call_id
        self._now = now or (lambda: datetime.now(cfg.tz))
        self._notify = notify
        self._greeting = cfg.greeting
        if calling is not None:
            self._greeting = (
                f"Hi{' ' + calling['name'] if calling['name'] else ''}, this is {cfg.agent_name}, the AI assistant from {cfg.business}. "
                "You asked us to get in touch, and this call is transcribed. Is now a good time?"
            )
        super().__init__(instructions=build_instructions(cfg, self._now(), calling), tools=[_stop_contact] if calling else [])

    async def on_enter(self) -> None:
        self.session.say(self._greeting)

    def _service(self, name: str):
        service = self.cfg.service(name)
        if service is None:
            raise ToolError("Unknown service. Use one of: " + ", ".join(s.name for s in self.cfg.services))
        return service

    @staticmethod
    def _contact(name: str, phone: str) -> tuple[str, str]:
        name = " ".join(name.split())
        digits = "".join(c for c in phone if c.isdigit())
        if not name:
            raise ToolError("Ask the caller for their name first.")
        if not 7 <= len(digits) <= 15:
            raise ToolError("That phone number looks incomplete. Ask the caller to repeat it.")
        return name[:80], ("+" if phone.strip().startswith("+") else "") + digits

    async def _publish(self, event: dict) -> None:
        if self._notify:
            await self._notify(event)

    @function_tool
    async def check_availability(self, context: RunContext, service: str, day: str) -> str:
        """Look up open appointment times for a service on one day.

        Args:
            service: Service name exactly as listed.
            day: Date as YYYY-MM-DD.
        """
        svc = self._service(service)
        try:
            wanted = date.fromisoformat(day)
        except ValueError:
            raise ToolError("day must be YYYY-MM-DD.") from None
        try:
            slots = self.store.free_slots(self.cfg, svc, wanted, self._now())
        except BookingError as e:
            return str(e)
        if not slots:
            return f"No times left on {wanted:%A} {wanted.isoformat()}. Offer another day."
        return f"Open start times on {wanted:%A} {wanted.isoformat()}: " + ", ".join(
            f"{s:%H:%M}" for s in slots
        )

    @function_tool
    async def book_appointment(
        self, context: RunContext, service: str, day: str, time: str, customer_name: str, phone: str
    ) -> str:
        """Book an appointment, after the caller has agreed to the details.

        Args:
            service: Service name exactly as listed.
            day: Date as YYYY-MM-DD.
            time: Start time as HH:MM in 24-hour time.
            customer_name: The caller's name.
            phone: The caller's phone number.
        """
        svc = self._service(service)
        name, number = self._contact(customer_name, phone)
        try:
            start = datetime.strptime(f"{day} {time}", "%Y-%m-%d %H:%M")
        except ValueError:
            raise ToolError("day must be YYYY-MM-DD and time must be HH:MM.") from None
        # Saving has no pause in it, so a caller talking over it can't leave it half
        # done. Blocking interruptions would also block them during the confirmation.
        try:
            booking = self.store.book(self.cfg, self.call_id, svc, start, name, number, self._now())
        except BookingError as e:
            raise ToolError(f"Not booked. {e} Check availability and offer another time.") from None
        await self._publish({"type": "booking", **booking})
        return f"Booked: {svc.name} on {start:%A} {day} at {time} for {name}, phone {number}."

    @function_tool
    async def take_message(self, context: RunContext, customer_name: str, phone: str, message: str) -> str:
        """Save a message for staff, who will call back.

        Args:
            customer_name: The caller's name.
            phone: The caller's phone number.
            message: What staff need to know, in one or two sentences.
        """
        name, number = self._contact(customer_name, phone)
        saved = self.store.add_message(self.cfg, self.call_id, name, number, message[:1000], self._now())
        await self._publish({"type": "message", **saved})
        return "Message saved for staff."

    @function_tool
    async def end_call(self, context: RunContext) -> None:
        """Say goodbye and hang up. Use only when the caller is clearly finished."""
        await context.wait_for_playout()
        await context.session.say(self.cfg.goodbye, allow_interruptions=False)
        context.session.shutdown()
