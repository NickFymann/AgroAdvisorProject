"""One server-side ADK request for checking the configured Gemini model."""

import asyncio
import os
import time

from google.adk.agents import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai.types import Content, Part


async def main() -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit("GOOGLE_API_KEY is not configured in the server environment")

    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    service = InMemorySessionService()
    session = await service.create_session(app_name="model_probe", user_id="probe")
    runner = Runner(
        agent=Agent(
            name="model_probe",
            model=model,
            instruction="Ответь на русском языке одним коротким предложением.",
        ),
        app_name="model_probe",
        session_service=service,
    )
    started = time.perf_counter()
    result = None
    async for event in runner.run_async(
        user_id="probe",
        session_id=session.id,
        new_message=Content(
            role="user", parts=[Part(text="Сколько будет два плюс два?")]
        ),
    ):
        if event.is_final_response() and event.content:
            result = " ".join(
                part.text for part in event.content.parts if part.text
            ).strip()
    elapsed = time.perf_counter() - started
    if not result:
        raise SystemExit(f"model={model}; result=empty; elapsed_s={elapsed:.2f}")
    print(f"model={model}; result={result}; elapsed_s={elapsed:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
