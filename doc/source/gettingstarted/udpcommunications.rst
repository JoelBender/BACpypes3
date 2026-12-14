.. BACpypes3 Addresses

UDP Communications
==================

BACnet devices communicate using UDP rather than TCP.  This is so
devices do not need to implement a full IP stack (although
many of them do because they support multiple protocols, including
having embedded web servers).

There are two types of UDP messages; *unicast* which is a message
from one specific IP address (and port) to another device's IP address
(and port); and *broadcast* messages which are sent by one device
and received and processed by all other devices that are listening
on that port.  BACnet uses both types of messages and your workstation
will need to receive both types.

To receive both unicast and broadcast addresses, BACpypes3
opens two sockets, one for unicast traffic and one that only listens
for broadcast messages.  The operating system will not allow two applications
to open the same socket at the same time so to run two BACnet applications at
the same time they need to be configured with different ports.

.. note::

    The BACnet protocol has been assigned port 47808 (hex 0xBAC0) by
    by the `Internet Assigned Numbers Authority <https://www.iana.org/>`_, and sequentially
    higher numbers are used in many applications (i.e. 47809, 47810,...).
    There are some BACnet routing and networking issues related to using these higher unoffical
    ports, but that is a topic for another tutorial.


Unicast Only
------------

Some applications only need the unicast socket, for example a foreign device
(BACnet broadcasts reach it as unicast messages forwarded by its BBMD), a
client that only talks to devices at known addresses, or an application that
must not listen on the shared broadcast port.

On Linux the broadcast socket is only opened when BACpypes3 knows the size
of the subnet and the port is not ephemeral, so any of these give a single
unicast socket:

=============================  ==============================================
Address                        Why there is no broadcast socket
=============================  ==============================================
``192.168.0.10``               no subnet mask, the broadcast address would be
                               the same as the unicast address
``192.168.0.10/32``            same, a ``/32`` "subnet" is just the host
``192.168.0.10:47809``         same, a port without a subnet mask
``192.168.0.10/24:0``          an :term:`ephemeral port` never listens for
                               broadcasts (the default for ``--foreign``)
=============================  ==============================================

For example::

    $ python3 -m bacpypes3 --address 192.168.0.10

When building the stack in code, ``IPv4DatagramServer`` and the link layer
classes (``NormalLinkLayer``, ``ForeignLinkLayer``, ``BBMDLinkLayer``) also
accept ``no_broadcast=True``, which skips the broadcast socket even when the
address has a subnet mask:

.. code-block:: python

    from bacpypes3.ipv4.link import NormalLinkLayer
    from bacpypes3.pdu import IPv4Address

    link_layer = NormalLinkLayer(IPv4Address("192.168.0.10/24"), no_broadcast=True)

A foreign device sends its broadcasts to its BBMD and drops the broadcasts it
receives, so ``ForeignLinkLayer`` (like ``ForeignApplication``) defaults to
``no_broadcast=True``; ``NormalLinkLayer`` and ``BBMDLinkLayer`` default to
``False``.  ``Application.from_args`` does not take ``no_broadcast``, use one
of the address forms above instead.

When the application provides its own socket with ``bind_socket`` it is used
for unicast traffic only and the application does not send or receive local
broadcasts, whatever the address or platform.  A socket can only be used by
one endpoint, so BACpypes3 does not open a broadcast socket alongside it:

.. code-block:: python

    import socket
    from bacpypes3.ipv4.link import NormalLinkLayer
    from bacpypes3.pdu import IPv4Address

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("192.168.0.10", 47808))

    link_layer = NormalLinkLayer(IPv4Address("192.168.0.10/24"), bind_socket=sock)

To have broadcasts as well, also provide a second socket bound to the subnet
broadcast address as ``bind_broadcast_socket``.  The address needs a subnet
mask, which is where the broadcast address for sending comes from; outgoing
broadcasts are sent from the unicast socket, so it needs ``SO_BROADCAST``.
``IPv4DatagramServer``, ``NormalLinkLayer``, ``BBMDLinkLayer``,
``NormalApplication`` and ``BBMDApplication`` accept it:

.. code-block:: python

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("192.168.0.10", 47808))

    broadcast_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    broadcast_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    broadcast_sock.bind(("192.168.0.255", 47808))

    link_layer = NormalLinkLayer(
        IPv4Address("192.168.0.10/24"),
        bind_socket=sock,
        bind_broadcast_socket=broadcast_sock,
    )

A ``bind_broadcast_socket`` without a ``bind_socket``, the same socket for
both, combined with ``no_broadcast=True``, or with an address that has no
subnet mask raises ``ValueError``.  A foreign device does not take broadcasts,
so ``ForeignLinkLayer`` and ``ForeignApplication`` don't accept one.

.. note::

    Without a broadcast socket the application can't *send* local broadcasts
    either: there is no broadcast address to send them to, so sending to a
    ``LocalBroadcast`` raises ``RuntimeError("no broadcast")``.  A foreign
    device sends its broadcasts through the BBMD instead.  On Windows there is
    never a separate broadcast socket that BACpypes3 opens, the unicast socket
    receives both, but sending a broadcast still needs the subnet mask.

BACnet/IPv6 has a single socket that is joined to the ``ff02::bac0``
multicast group.  To have unicast only, create and bind the socket yourself
and pass it as ``bind_socket``; it is used as-is, so it is not joined to the
group:

.. code-block:: python

    import socket
    from bacpypes3.ipv6 import IPv6DatagramServer
    from bacpypes3.pdu import IPv6Address

    sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    sock.bind(("2001:db8::10", 47808, 0, 0))

    server = IPv6DatagramServer(IPv6Address("[2001:db8::10]:47808"), bind_socket=sock)


Port In Use
-----------

On Linux the unicast socket is opened *exclusively* by default, so if another
process still has the port (for example the previous instance of your
application hasn't finished shutting down) binding fails with
``[Errno 98] Address already in use``.  The broadcast socket is always shared
because every socket sharing a port gets its own copy of a broadcast, which
lets several applications on the same subnet (on different IP addresses of a
multi-homed host) listen for broadcasts on the same port.

To share the unicast socket as well, use ``--reuse-port`` (or the
``BACPYPES_REUSE_PORT`` environment variable, or the ``reuse_port`` setting).
This is rarely what you want: both applications bind successfully and the
kernel splits the unicast traffic between them, each peer address going to
one or the other.  Windows does not support ``SO_REUSEPORT`` and ignores this
setting.

BACnet/IPv6 uses a single socket for both unicast and the ``ff02::bac0``
multicast group, so the same rule applies to it: the socket is exclusive by
default, and with ``--reuse-port`` every application sharing the port gets a
copy of each multicast while unicast traffic is split between them.

Retrying
--------

The sockets are bound by tasks that retry when binding fails, which covers
both a port that is still in use and an interface that isn't up yet during
boot.  The first failure is reported on stderr::

    bacpypes3: cannot bind UDP 10.0.1.71:47808: [Errno 98] Address already in use, retrying every 1.0s

The retry behavior is controlled by two settings, each of which can be given
on the command line, as an environment variable, or in a configuration file:

=============================  ====================================  =======
Command line                   Environment variable                  Default
=============================  ====================================  =======
``--endpoint-retry-interval``  ``BACPYPES_ENDPOINT_RETRY_INTERVAL``  1.0
``--endpoint-retry-count``     ``BACPYPES_ENDPOINT_RETRY_COUNT``     0
=============================  ====================================  =======

A retry count of zero means keep trying forever.  The application can wait
for the sockets to be bound with ``await app.ready()``; with a non-zero retry
count it raises the ``OSError`` when the retries have been exhausted, so the
application can back off and try again, or give up:

.. code-block:: python

    while True:
        app = Application.from_args(args)
        try:
            await app.ready()
            break
        except OSError as err:
            sys.stderr.write(f"socket error: {err}, restarting in 5s\n")
            app.close()
            await asyncio.sleep(5)

See ``samples/endpoint-retry.py`` for a complete example.  The
``IPv4DatagramServer`` and ``IPv6DatagramServer`` classes also accept
``reuse_port``, ``retry_interval`` and ``retry_count`` keyword arguments which
override the settings.

BACnet/SC network ports follow the same settings, and ``await app.ready()``
waits for them too:

* The listening sockets of the hub function and of accepting direct
  connections, if the port has them, are bound and retried exactly like the
  datagram sockets, every ``endpoint_retry_interval`` seconds and up to
  ``endpoint_retry_count`` attempts, then ``ready()`` raises the ``OSError``.
* Then the hub connection.  The retry count limits the failed attempts to
  make the *first* connection, the primary and the failover hub each count as
  an attempt, then ``ready()`` raises a ``ConnectionError`` (an ``OSError``,
  so the loop above handles it too).  The time between attempts is not the
  retry interval, it is the reconnect time of the Network Port
  (``SC_Minimum_Reconnect_Time`` doubling up to ``SC_Maximum_Reconnect_Time``,
  Clause AB.6.1).  Once the node has been connected the hub connection is
  maintained whatever the count, as the standard requires.

The ``samples/sc`` programs wait with ``await app.ready()`` rather than on the
hub connector directly.

Both servers, and the IPv4 ``NormalLinkLayer``, ``ForeignLinkLayer`` and
``BBMDLinkLayer``, also accept a ``bind_socket``: a socket the application has
already created and bound.  It is used as-is and is not retried.  For IPv4 it
is unicast only unless a ``bind_broadcast_socket`` is also provided (see
`Unicast Only`_ above), and for IPv6 joining the multicast group is up to the
application.
