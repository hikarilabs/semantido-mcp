"""Chat with the agent in a terminal, with an in-memory checkpointer and store.

    uv run python scripts/chat.py [--user-id alice] [--model provider:model]

Commands:  /remember <fact>   save a long-term memory for this user
           /new               start a new thread
           /quit              exit
"""

import argparse
import asyncio
import logging
import uuid

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from semantic_agent.context import Context
from semantic_agent.graph import build_graph
from semantic_agent.memory import remember
from semantic_agent.settings import get_settings


def parse_args() -> argparse.Namespace:
    defaults = Context()
    parser = argparse.ArgumentParser(description="Chat with the agent in a terminal.")
    parser.add_argument("--user-id", default="local-user")
    parser.add_argument("--model", default=defaults.model, help="planner + responder model")
    parser.add_argument("--executor-model", default=defaults.executor_model)
    parser.add_argument("--max-steps", type=int, default=defaults.max_steps)
    return parser.parse_args()


async def chat(context: Context) -> None:
    store = InMemoryStore()
    app = build_graph().compile(checkpointer=InMemorySaver(), store=store)
    thread_id = uuid.uuid4().hex
    print("Chatting with the agent. /remember <fact>, /new, /quit")

    while True:
        try:
            text = (await asyncio.to_thread(input, "\nyou> ")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/new":
            thread_id = uuid.uuid4().hex
            print("(new thread)")
            continue
        if text.startswith("/remember "):
            await remember(store, context.user_id, text.removeprefix("/remember ").strip())
            print("(saved)")
            continue

        config = {"configurable": {"thread_id": thread_id}}
        stream = app.astream(
            {"messages": [HumanMessage(text)]}, config, context=context, stream_mode="updates"
        )
        async for update in stream:
            for node, values in update.items():
                if node == "plan":
                    print(f"  [plan] {values['plan'] or 'ready to answer'}")
                elif node == "act":
                    step = values["past_steps"][-1]
                    print(f"  [act]  {step['step']}\n         -> {step['result']}")
                elif node == "respond":
                    print(f"\nagent> {values['messages'][-1].text}")


def main() -> None:
    load_dotenv()
    args = parse_args()
    logging.basicConfig(
        level=get_settings().log_level, format="%(levelname)s %(name)s: %(message)s"
    )
    context = Context(
        user_id=args.user_id,
        model=args.model,
        executor_model=args.executor_model,
        max_steps=args.max_steps,
    )
    asyncio.run(chat(context))


if __name__ == "__main__":
    main()
