"""
Program Object

A Program object is the network-visible view of an application program, a
process in the device (Clause 12.22).  A client controls it by writing
Program_Change, the object follows the state transitions of Figure 12-3, and
Program_State, Reason_For_Halt, Description_Of_Halt and Out_Of_Service show
where it is.

The application program itself is a subclass that fills in the hooks:

    load()      LOADING, "preparing for execution" of a built in program
    setup()     the initialization entry point, before run() when the
                program is loaded or restarted, not when it resumes
    run()       RUNNING, the body of the program
    unload()    UNLOADING, release what load() acquired

and calls waiting() around something it waits for.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar, Union

from ..basetypes import ProgramError, ProgramRequest, ProgramState, PropertyIdentifier
from ..debugging import ModuleLogger, bacpypes_debugging
from ..errors import PropertyError
from ..object import ProgramObject as _ProgramObject
from ..primitivedata import ObjectType

from .object import Object as _Object

# some debugging
_debug = 0
_log = ModuleLogger(globals())

# register the local ProgramObject with the BACpypes vendor information
_vendor_id = 999

T = TypeVar("T")

# these properties are read-only, the object keeps them up to date
_READ_ONLY = ("programState", "reasonForHalt", "descriptionOfHalt", "outOfService")


@bacpypes_debugging
class ProgramObject(_Object, _ProgramObject):
    """
    A local Program object.  Writing Program_Change starts a task that
    honors the request and sets it back to READY, and while the request is
    pending another write is rejected.  The load(), setup(), run() and
    unload() hooks run in a separate task that is cancelled when a request
    halts, restarts or unloads the program.
    """

    _debug: Callable[..., None]

    objectType = ObjectType.program

    _program_loaded: bool
    _program_task: Optional[asyncio.Task]
    _program_change_task: Optional[asyncio.Task]

    def __init__(self, **kwargs: Any) -> None:
        if _debug:
            ProgramObject._debug("__init__ %r", kwargs)

        default_kwargs: Dict[str, Any] = {
            "programState": ProgramState.idle,
            "programChange": ProgramRequest.ready,
            "reasonForHalt": ProgramError.normal,
            "descriptionOfHalt": "",
            "outOfService": True,
        }
        default_kwargs.update(kwargs)
        super().__init__(**default_kwargs)

        self._program_loaded = False
        self._program_task = None
        self._program_change_task = None

    #
    #   hooks for the application program
    #

    async def load(self) -> None:
        """Load the program.  If this raises an exception the program goes
        back to IDLE with Reason_For_Halt LOAD_FAILED."""

    async def setup(self) -> None:
        """Set up the program at its initialization entry point, called
        before run() when the program is loaded or restarted."""

    async def run(self) -> None:
        """The program.  It is cancelled to halt, restart or unload it, an
        exception halts it with Reason_For_Halt INTERNAL, and returning
        halts it with Reason_For_Halt NORMAL.  Run after a halt calls it
        again without setup(), so a program that resumes where it left off
        keeps track of that itself."""

    async def unload(self) -> None:
        """Unload the program, after which it is IDLE."""

    async def waiting(self, awaitable: Awaitable[T]) -> T:
        """Await something with Program_State WAITING, then go back to
        RUNNING, also when it raises an exception that run() might handle,
        for example a timeout.  Called from run()."""
        if _debug:
            ProgramObject._debug("waiting %r", awaitable)
        self._program_set_state(ProgramState.waiting)
        try:
            result = await awaitable
        except Exception:
            # whoever halted the program has already set the new state
            if self._program_executing:
                self._program_set_state(ProgramState.running)
            raise
        self._program_set_state(ProgramState.running)
        return result

    def halt(
        self,
        reason: ProgramError = ProgramError.other,
        description: str = "",
    ) -> None:
        """Halt the program from the inside, or by some local means rather
        than a Program_Change request."""
        if _debug:
            ProgramObject._debug("halt %r %r", reason, description)
        if not self._program_executing:
            raise RuntimeError(f"program is {self.programState}, not running")
        if self._program_task is not None:
            self._program_task.cancel()
        self._program_set_state(ProgramState.halted, reason, description)

    #
    #   state
    #

    def _program_set_state(
        self,
        state: ProgramState,
        reason: Optional[ProgramError] = None,
        description: Optional[str] = None,
    ) -> None:
        """Change the state by assignment so the property monitors are told,
        the program is in service while it is loaded (Clause 12.22)."""
        if _debug:
            ProgramObject._debug(
                "_program_set_state %r %r %r", state, reason, description
            )
        if reason is not None:
            self.reasonForHalt = reason
        if description is not None:
            self.descriptionOfHalt = description
        self.programState = state

        # when Out_Of_Service is TRUE the Reliability is decoupled from the
        # program and writable (Clause 12.22, items b through d), which is
        # not supported yet
        self.outOfService = (state == ProgramState.idle) or not self._program_loaded

    async def _program_stop(self) -> None:
        """Cancel the program task and wait for it to finish."""
        task, self._program_task = self._program_task, None
        if (task is not None) and not task.done():
            task.cancel()
            await asyncio.wait([task])

    def _program_start(self, coro: Awaitable[None]) -> None:
        self._program_task = asyncio.ensure_future(coro)

    async def _program_load_and_run(self) -> None:
        try:
            await self.load()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if _debug:
                ProgramObject._debug("    - load failed: %r", err)
            self._program_set_state(
                ProgramState.idle, ProgramError.loadFailed, str(err)
            )
            return

        self._program_loaded = True
        self._program_set_state(ProgramState.running)
        await self._program_run(setup=True)

    def _program_start_run(self, setup: bool) -> None:
        """Start the program, it is RUNNING before the task starts so the
        new state shows when Program_Change is back to READY."""
        self._program_set_state(ProgramState.running, ProgramError.normal, "")
        self._program_start(self._program_run(setup))

    async def _program_run(self, setup: bool) -> None:
        try:
            if setup:
                await self.setup()
            await self.run()
        except asyncio.CancelledError:
            # whoever cancelled the program sets the new state
            raise
        except Exception as err:
            if _debug:
                ProgramObject._debug("    - internal error: %r", err)
            if self._program_executing:
                self._program_set_state(
                    ProgramState.halted, ProgramError.internal, str(err)
                )
            return

        # unless the program halted itself
        if self._program_executing:
            self._program_set_state(ProgramState.halted, ProgramError.normal, "")

    @property
    def _program_executing(self) -> bool:
        return self.programState in (ProgramState.running, ProgramState.waiting)

    async def _program_unload(self) -> None:
        try:
            await self.unload()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if _debug:
                ProgramObject._debug("    - unload failed: %r", err)
            self._program_set_state(ProgramState.idle, ProgramError.other, str(err))
            return

        self._program_set_state(ProgramState.idle, ProgramError.normal, "")

    async def _program_do_change(self, request: ProgramRequest) -> None:
        """Honor a Program_Change request, the transitions of Figure 12-3.
        A request that isn't a transition from the current state is
        accepted and nothing changes."""
        if _debug:
            ProgramObject._debug("_program_do_change %r", request)
        try:
            state = self.programState

            if request == ProgramRequest.ready:
                pass

            elif state == ProgramState.idle:
                if request in (
                    ProgramRequest.load,
                    ProgramRequest.run,
                    ProgramRequest.restart,
                ):
                    self._program_set_state(
                        ProgramState.loading, ProgramError.normal, ""
                    )
                    self._program_start(self._program_load_and_run())

            elif state == ProgramState.loading:
                if request == ProgramRequest.unload:
                    await self._program_unload_request()

            elif state in (ProgramState.running, ProgramState.waiting):
                if request == ProgramRequest.halt:
                    await self._program_stop()
                    self._program_set_state(
                        ProgramState.halted, ProgramError.program, "halt requested"
                    )
                elif request == ProgramRequest.unload:
                    await self._program_unload_request()
                elif (state == ProgramState.running) and request in (
                    ProgramRequest.load,
                    ProgramRequest.restart,
                ):
                    await self._program_stop()
                    self._program_start_run(setup=True)

            elif state == ProgramState.halted:
                # a program halted by halt() may still be finishing
                if request != ProgramRequest.halt:
                    await self._program_stop()
                if request == ProgramRequest.run:
                    self._program_start_run(setup=False)
                elif request in (ProgramRequest.load, ProgramRequest.restart):
                    if self._program_loaded:
                        self._program_start_run(setup=True)
                    else:
                        # a program that isn't completely loaded is loaded
                        # rather than restarted
                        self._program_set_state(
                            ProgramState.loading, ProgramError.normal, ""
                        )
                        self._program_start(self._program_load_and_run())
                elif request == ProgramRequest.unload:
                    await self._program_unload_request()

            # every request is ignored while unloading

        finally:
            self.programChange = ProgramRequest.ready

    async def _program_unload_request(self) -> None:
        await self._program_stop()
        self._program_loaded = False
        self._program_set_state(ProgramState.unloading)
        self._program_start(self._program_unload())

    #
    #   Program_Change (Clause 12.22)
    #

    async def write_property(  # type: ignore[override]
        self,
        attr: Union[int, str],
        value: Any,
        index: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> None:
        """Writing Program_Change requests a change to the state of the
        program, the properties that show the state are read-only."""
        if _debug:
            ProgramObject._debug("write_property %r %r", attr, value)
        if isinstance(attr, int):
            attr = PropertyIdentifier(attr).attr

        if attr in _READ_ONLY:
            raise PropertyError("writeAccessDenied")

        if attr == "programChange":
            if index is not None:
                raise PropertyError("propertyIsNotAnArray")
            try:
                request = ProgramRequest(value)
            except (TypeError, ValueError):
                raise PropertyError("valueOutOfRange")
            if int(request) not in ProgramRequest._enum_map.values():
                raise PropertyError("valueOutOfRange")

            # a previous request has not been honored yet
            if self.programChange != ProgramRequest.ready:
                raise PropertyError("writeAccessDenied")

            self.programChange = request
            self._program_change_task = asyncio.ensure_future(
                self._program_do_change(request)
            )
            return

        await super().write_property(attr, value, index, priority)

    def _pre_delete(self) -> None:
        if _debug:
            ProgramObject._debug("_pre_delete")
        super()._pre_delete()

        for task in (self._program_change_task, self._program_task):
            if (task is not None) and not task.done():
                task.cancel()
        self._program_change_task = self._program_task = None
