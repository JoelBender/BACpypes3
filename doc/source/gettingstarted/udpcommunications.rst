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

Both servers, and the IPv4 ``NormalLinkLayer``, ``ForeignLinkLayer`` and
``BBMDLinkLayer``, also accept a ``bind_socket``: a socket the application has
already created and bound.  It is used as-is and is not retried; it is only
used for the unicast endpoint (an IPv4 broadcast endpoint gets its own
socket), and for IPv6 joining the multicast group is up to the application.
