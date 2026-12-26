import asyncio
import signal
from typing import List, Optional

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style

from ev3_chat.core.cli_chat import CliChat


class CommandAutoSuggest(AutoSuggest):
    def __init__(self, prompts: List):
        self.prompts = prompts
        self.prompt_dict = {prompt.name: prompt for prompt in prompts}

    def get_suggestion(
        self, buffer: Buffer, document: Document
    ) -> Optional[Suggestion]:
        text = document.text

        if not text.startswith("/"):
            return None

        parts = text[1:].split()

        if len(parts) == 1:
            cmd = parts[0]
            if cmd in self.prompt_dict:
                prompt = self.prompt_dict[cmd]
                if prompt.arguments:
                    return Suggestion(f" {prompt.arguments[0].name}")

        return None


class UnifiedCompleter(Completer):
    def __init__(self):
        self.prompts = []
        self.prompt_dict = {}
        self.tools: list[str] = []

    def update_prompts(self, prompts: List):
        self.prompts = prompts
        self.prompt_dict = {prompt.name: prompt for prompt in prompts}

    def update_tools(self, tools: list[str]):
        self.tools = tools

    def get_completions(self, document, complete_event):
        text = document.text
        text_before_cursor = document.text_before_cursor

        if text.startswith("/"):
            parts = text[1:].split()

            if len(parts) <= 1 and not text.endswith(" "):
                cmd_prefix = parts[0] if parts else ""
                for prompt in self.prompts:
                    if prompt.name.startswith(cmd_prefix):
                        yield Completion(
                            prompt.name,
                            start_position=-len(cmd_prefix),
                            display=f"/{prompt.name}",
                            display_meta=prompt.description or "",
                        )
                return

        # Suggest EV3 tool names when typing a bare word
        word = text_before_cursor.split()[-1] if text_before_cursor.strip() else ""
        if word and not word.startswith("/"):
            for name in self.tools:
                if name.lower().startswith(word.lower()):
                    yield Completion(
                        name,
                        start_position=-len(word),
                        display=name,
                        display_meta="EV3 tool",
                    )


class CliApp:
    def __init__(self, agent: CliChat):
        self.agent = agent
        self.tools: list[str] = []
        self.prompts = []

        self.completer = UnifiedCompleter()
        self.command_autosuggester = CommandAutoSuggest([])
        self.kb = KeyBindings()

        @self.kb.add("/")
        def _(event):
            buffer = event.app.current_buffer
            if buffer.document.is_cursor_at_the_end and not buffer.text:
                buffer.insert_text("/")
                buffer.start_completion(select_first=False)
            else:
                buffer.insert_text("/")

        self.history = InMemoryHistory()
        self.session = PromptSession(
            completer=self.completer,
            history=self.history,
            key_bindings=self.kb,
            style=Style.from_dict(
                {
                    "prompt": "#aaaaaa",
                    "completion-menu.completion": "bg:#222222 #ffffff",
                    "completion-menu.completion.current": "bg:#444444 #ffffff",
                }
            ),
            complete_while_typing=True,
            complete_in_thread=True,
            auto_suggest=self.command_autosuggester,
        )

    async def initialize(self):
        await self.refresh_tools()
        await self.refresh_prompts()
        if self.tools:
            print(f"EV3 tools ready: {', '.join(self.tools)}")
        print("Type a command (e.g. 'move forward').")
        print("Ctrl+C stops the robot while it is busy, or quits from this prompt.\n")

    async def refresh_tools(self):
        try:
            self.tools = await self.agent.list_tool_names()
            self.completer.update_tools(self.tools)
        except Exception as e:
            print(f"Error refreshing tools: {e}")

    async def refresh_prompts(self):
        try:
            self.prompts = await self.agent.list_prompts()
            self.completer.update_prompts(self.prompts)
            self.command_autosuggester = CommandAutoSuggest(self.prompts)
            self.session.auto_suggest = self.command_autosuggester
        except Exception as e:
            print(f"Error refreshing prompts: {e}")

    async def _stop_robot(self) -> None:
        print("\nStopping the robot... (Ctrl+C again to quit)")
        try:
            await self.agent.stop_robot()
        except Exception as e:
            print(f"WARNING: could not confirm that the robot stopped: {e}\n")
        else:
            print("Robot stopped.\n")

    async def _answer(self, query: str) -> Optional[str]:
        """Run a query. Ctrl+C cancels it and stops the robot; then this returns None."""
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(self.agent.run(query))
        interrupted = False

        def on_ctrl_c(*_):
            nonlocal interrupted
            interrupted = True
            signal.signal(signal.SIGINT, previous_handler)  # a second press quits
            loop.call_soon_threadsafe(task.cancel)

        previous_handler = signal.signal(signal.SIGINT, on_ctrl_c)
        response = None
        try:
            response = await task
        except (asyncio.CancelledError, Exception):
            if not interrupted:  # otherwise nothing may get in the way of the stop
                raise
        finally:
            signal.signal(signal.SIGINT, previous_handler)

        # The query is cancelled first so the model cannot start another move after this.
        if interrupted:
            await self._stop_robot()
        return response

    async def run(self):
        while True:
            try:
                user_input = await self.session.prompt_async("> ")
                if not user_input.strip():
                    continue

                try:
                    response = await self._answer(user_input)
                except Exception as e:
                    print(f"\nRequest failed: {e}\n")
                    continue
                if response is not None:
                    print(f"\nResponse:\n{response}\n")

            except KeyboardInterrupt:
                break
            except EOFError:
                break
