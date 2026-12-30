"""
Test the Life Cycle of Local Objects
------------------------------------

Creating a local object does not start anything.  The rest of its
initialization, _post_init(), starts when it is added to an application, or
when the application starts up if it was added before the event loop was
running.  Deleting an object, closing the application, or an application
that could not be built, stops what the objects started: event and fault
algorithms, schedule interpretation and writes, and COV subscriptions.
"""

import asyncio
import contextlib
import gc
from unittest.mock import AsyncMock, MagicMock

import pytest

from bacpypes3.apdu import SubscribeCOVRequest
from bacpypes3.app import Application
from bacpypes3.basetypes import (
    DailySchedule,
    LimitEnable,
    PriorityValue,
    TimeValue,
)
from bacpypes3.local.analog import AnalogInputObject, AnalogValueObjectIR
from bacpypes3.local.device import DeviceObject
from bacpypes3.local.networkport import NetworkPortObject
from bacpypes3.local.schedule import ScheduleObject
from bacpypes3.object import NotificationClassObject
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import Null, ObjectIdentifier, Real, Time
from bacpypes3.vlan import VirtualNetwork


def _device():
    return DeviceObject(
        objectIdentifier=("device", 1), objectName="Device-1", vendorIdentifier=999
    )


def _schedule(**kwargs):
    return ScheduleObject(
        objectIdentifier=("schedule", 1),
        objectName="Schedule-1",
        scheduleDefault=Real(1.0),
        weeklySchedule=[
            DailySchedule(
                daySchedule=[TimeValue(time=Time("08:00:00"), value=Real(2.0))]
            )
        ]
        * 7,
        **kwargs,
    )


def _analog_value_ir():
    return AnalogValueObjectIR(
        objectIdentifier=("analog-value", 1),
        objectName="AV-1",
        presentValue=Real(50.0),
        priorityArray=[PriorityValue(null=Null(())) for _ in range(16)],
        relinquishDefault=Real(50.0),
        notificationClass=1,
        timeDelay=10,
        highLimit=90.0,
        lowLimit=10.0,
        deadband=1.0,
        limitEnable=LimitEnable([1, 1]),
    )


def _notification_class():
    return NotificationClassObject(
        objectIdentifier=("notification-class", 1),
        objectName="NC-1",
        notificationClass=1,
        priority=[1, 1, 1],
        ackRequired=[0, 0, 0],
    )


def test_construction_starts_nothing():
    """Without a running loop, like a plain test, nothing is left pending."""
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        _device()
        _schedule()
        assert not asyncio.all_tasks(loop)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def test_construction_starts_nothing_in_a_running_loop():
    before = asyncio.all_tasks()
    schedule = _schedule()
    assert schedule._post_init_task is None
    assert schedule._interpret_schedule_handle is None
    assert asyncio.all_tasks() == before


async def test_post_init_starts_when_added():
    app = Application()
    try:
        app.add_object(_device())
        schedule = _schedule()
        app.add_object(schedule)
        assert schedule._post_init_task is not None

        await schedule._post_init_task
        assert schedule._interpret_schedule_handle is not None
    finally:
        app.close()


@contextlib.contextmanager
def _no_running_loop():
    """Add objects as if the event loop were not running yet."""
    get_running_loop = asyncio.get_running_loop

    def no_running_loop():
        raise RuntimeError("no running event loop")

    asyncio.get_running_loop = no_running_loop
    try:
        yield
    finally:
        asyncio.get_running_loop = get_running_loop


class _UnreadyLinkLayer:
    """A link layer whose socket could not be bound."""

    async def ready(self):
        raise OSError("address already in use")


async def test_post_init_deferred_starts_in_ready_that_fails():
    """Objects added before the event loop is running don't depend on the
    link layers, they start when ready() is awaited even when it raises."""
    app = Application()
    schedule = _schedule()
    with _no_running_loop():
        app.add_object(_device())
        app.add_object(schedule)
    app.link_layers["unready"] = _UnreadyLinkLayer()
    try:
        assert schedule._post_init_task is None

        with pytest.raises(OSError, match="already in use"):
            await app.ready()
        assert schedule._post_init_task is not None
        assert app._deferred_post_init == []
        await schedule._post_init_task
        assert schedule._interpret_schedule_handle is not None
    finally:
        del app.link_layers["unready"]
        app.close()


async def test_post_init_deferred_starts_with_next_object():
    """An application built by hand might call neither ready() nor
    startup(), the objects added before the event loop was running start
    when an object is added in the loop, before that one."""
    app = Application()
    schedule = _schedule()
    with _no_running_loop():
        app.add_object(_device())
        app.add_object(schedule)
    try:
        assert schedule._post_init_task is None

        av = AnalogInputObject(
            objectIdentifier=("analog-input", 1),
            objectName="AI-1",
            presentValue=Real(1.0),
            units="percent",
        )
        app.add_object(av)
        assert schedule._post_init_task is not None
        assert av._post_init_task is not None
        assert app._deferred_post_init == []
        await schedule._post_init_task
        assert schedule._interpret_schedule_handle is not None
    finally:
        app.close()


async def test_post_init_deferred_deleted_object_not_started():
    """An object deleted before the loop was running doesn't start."""
    app = Application()
    schedule = _schedule()
    with _no_running_loop():
        app.add_object(_device())
        app.add_object(schedule)
        app.delete_object(schedule)
    try:
        await app.ready()
        assert schedule._post_init_task is None
        assert app._deferred_post_init == []
    finally:
        app.close()


async def test_post_init_deferred_until_startup():
    """Objects added before the event loop is running start in startup()."""
    app = Application()
    schedule = _schedule()

    # add_object as if there were no running loop
    get_running_loop = asyncio.get_running_loop

    def no_running_loop():
        raise RuntimeError("no running event loop")

    asyncio.get_running_loop = no_running_loop
    try:
        app.add_object(_device())
        app.add_object(schedule)
    finally:
        asyncio.get_running_loop = get_running_loop
    try:
        assert schedule._post_init_task is None
        assert schedule in app._deferred_post_init

        await app.startup()
        assert schedule._post_init_task is not None
        await schedule._post_init_task
        assert schedule._interpret_schedule_handle is not None
    finally:
        app.close()


async def test_delete_stops_schedule():
    app = Application()
    try:
        app.add_object(_device())
        schedule = _schedule()
        app.add_object(schedule)
        await schedule._post_init_task
        handle = schedule._interpret_schedule_handle

        write_task = asyncio.ensure_future(asyncio.sleep(10))
        schedule._write_tasks.add(write_task)

        app.delete_object(schedule)
        assert handle.cancelled()
        assert schedule._interpret_schedule_handle is None
        await asyncio.sleep(0)
        assert write_task.cancelled()
        assert schedule._app is None
    finally:
        app.close()


async def test_delete_before_post_init_runs():
    app = Application()
    try:
        app.add_object(_device())
        schedule = _schedule()
        app.add_object(schedule)
        post_init_task = schedule._post_init_task

        app.delete_object(schedule)
        await asyncio.sleep(0)
        assert post_init_task.cancelled()
    finally:
        app.close()


async def test_delete_stops_event_algorithm():
    app = Application()
    try:
        app.add_object(_device())
        app.add_object(_notification_class())
        av = _analog_value_ir()
        app.add_object(av)
        await av._post_init_task

        algorithm = av._event_algorithm
        assert algorithm._parameters
        monitors = sum(len(m) for m in av._property_monitors.values())

        # a transition waiting for the time delay
        algorithm._transition_state = 1
        algorithm._transition_timeout_handle = asyncio.get_running_loop().call_later(
            10, algorithm.state_transition_delayed
        )
        handle = algorithm._transition_timeout_handle

        app.delete_object(av)
        assert handle.cancelled()
        assert algorithm._transition_timeout_handle is None
        assert not algorithm._parameters
        assert sum(len(m) for m in av._property_monitors.values()) < monitors
    finally:
        app.close()


async def _subscribe(app, obj_id, lifetime=120):
    app.response = AsyncMock()
    app.request = MagicMock(return_value=None)
    request = SubscribeCOVRequest(
        subscriberProcessIdentifier=1,
        monitoredObjectIdentifier=obj_id,
        issueConfirmedNotifications=False,
        lifetime=lifetime,
    )
    request.pduSource = Address("192.0.2.10")
    await app.do_SubscribeCOVRequest(request)
    await asyncio.sleep(0)
    return app._cov_detections[obj_id].cov_subscriptions[0]


async def test_delete_cancels_cov_subscriptions():
    app = Application()
    try:
        app.add_object(_device())
        ai = AnalogInputObject(
            objectIdentifier=("analog-input", 1), objectName="AI-1", presentValue=1.0
        )
        app.add_object(ai)
        obj_id = ObjectIdentifier("analog-input,1")
        subscription = await _subscribe(app, obj_id)
        handle = subscription.cancel_handle

        app.delete_object(ai)
        assert handle.cancelled()
        assert obj_id not in app._cov_detections
        assert not any(ai._property_monitors.values())
    finally:
        app.close()


async def test_close_stops_objects():
    app = Application()
    app.add_object(_device())
    schedule = _schedule()
    app.add_object(schedule)
    ai = AnalogInputObject(
        objectIdentifier=("analog-input", 1), objectName="AI-1", presentValue=1.0
    )
    app.add_object(ai)
    await schedule._post_init_task
    handle = schedule._interpret_schedule_handle
    obj_id = ObjectIdentifier("analog-input,1")
    subscription = await _subscribe(app, obj_id)
    cancel_handle = subscription.cancel_handle

    app.close()
    assert handle.cancelled()
    assert cancel_handle.cancelled()
    assert obj_id not in app._cov_detections

    # the objects are still there, and closing again is fine
    assert app.get_object_id(ObjectIdentifier("schedule,1")) is schedule
    app.close()


async def test_failed_build_closes_link_layers(monkeypatch):
    network_name = "lifecycle-failed-build"
    VirtualNetwork(network_name)

    def port(instance, mac):
        return NetworkPortObject(
            objectIdentifier=("network-port", instance),
            objectName="Port",
            networkType="virtual",
            protocolLevel="bacnet-application",
            networkInterfaceName=network_name,
            macAddress=mac,
        )

    closed = []
    close_link_layer = Application._close_link_layer

    def spy(self, link_layer):
        closed.append(link_layer)
        close_link_layer(self, link_layer)

    monkeypatch.setattr(Application, "_close_link_layer", spy)

    schedule = _schedule()
    objects = [_device(), schedule, port(1, b"\x01"), port(2, b"\x02")]
    with pytest.raises(RuntimeError, match="already an object with name"):
        Application.from_object_list(objects)

    # the first port was added and has a link layer, it was closed
    assert len(closed) == 1
    assert all(obj._app is None for obj in objects)
    await asyncio.sleep(0)
    assert schedule._interpret_schedule_handle is None

    # nothing left running for the objects
    gc.collect()
    assert schedule._post_init_task is None or schedule._post_init_task.done()
