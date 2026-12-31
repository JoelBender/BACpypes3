.. BACpypes3 Bit Strings

Bit Strings
===========

A BACnet bit string is a sequence of bits, each one true or false, like the
**Status_Flags** property of most objects.  Many bit strings give their bits
names in the ASN.1 definitions of Clause 21, and BACpypes3 uses those names
wherever it can.

BACpypes3 has two ways of writing a bit string, and it helps to keep them
apart:

* **in Python** a bit string *is* its bits, a list of 0's and 1's
* **in JSON and RDF** a bit string is the list of bits that are *set*, by
  name or position

For the four bits of **Status_Flags** with *in-alarm* and *overridden* set:

.. list-table::
    :header-rows: 1

    * - Form
      - Value
    * - Python, the bits
      - ``[1, 0, 1, 0]``
    * - ``str()`` of the Python value
      - ``in-alarm;overridden``
    * - JSON
      - ``["in-alarm", "overridden"]``
    * - RDF (Turtle)
      - ``( bacnet:StatusFlags.in-alarm bacnet:StatusFlags.overridden )``

In Python
---------

A bit string class names its bits with integer class attributes.  The
attribute names are turned into their ASN.1 form, so ``inAlarm`` is the
``in-alarm`` bit:

.. code-block:: python

    class StatusFlags(BitString):
        inAlarm = 0
        fault = 1
        overridden = 2
        outOfService = 3

A value is a list, so the bits can be read and written by position, and
also by name:

.. code-block:: python

    >>> flags = StatusFlags([1, 0, 1, 0])
    >>> flags
    <StatusFlags: in-alarm;overridden>
    >>> list(flags)
    [1, 0, 1, 0]
    >>> flags[2], flags["overridden"]
    (1, 1)
    >>> flags["fault"] = 1
    >>> str(flags)
    'in-alarm;fault;overridden'

A value is never shorter than its named bits, missing bits are 0:

.. code-block:: python

    >>> list(StatusFlags([]))
    [0, 0, 0, 0]

Creating a value
~~~~~~~~~~~~~~~~

The constructor accepts any of these:

* **a list of only 0's and 1's**, which are the bits themselves,
  ``StatusFlags([1, 0, 1, 0])``
* **a list of the bits that are set**, as names, integer positions, or
  positions as strings, in any mix: ``StatusFlags(["in-alarm", 2])``,
  ``StatusFlags([0, 2])``, and ``StatusFlags(["0", "2"])`` are all
  *in-alarm* and *overridden*
* **a string** of names or positions separated by semicolons,
  ``StatusFlags("in-alarm;2")``, and ``""`` for no bits set

.. caution::

    The first two forms overlap.  A list made entirely of the integers 0 and
    1 is always taken as the bits themselves, never as positions:

    .. code-block:: python

        >>> StatusFlags([1])          # the bits, bit 0 is set
        <StatusFlags: in-alarm>
        >>> StatusFlags([2])          # a position, bit 2 is set
        <StatusFlags: overridden>
        >>> StatusFlags([0, 1])       # the bits, bit 1 is set
        <StatusFlags: fault>
        >>> StatusFlags([0, 3])       # positions, bits 0 and 3 are set
        <StatusFlags: in-alarm;out-of-service>

    When the positions might be only 0 and 1, use names, strings like
    ``["0", "1"]``, or the string ``"0;1"``.  As soon as one element is
    something other than the integer 0 or 1, every integer in the list is a
    position, so ``["in-alarm", 1]`` is *in-alarm* and *fault*.

Positions past the named bits make the value longer, and an unknown name or a
negative position is an error:

.. code-block:: python

    >>> list(StatusFlags(["in-alarm", 5]))
    [1, 0, 0, 0, 0, 1]
    >>> StatusFlags(["bogus"])
    Traceback (most recent call last):
    ...
    ValueError: StatusFlags: unknown bit name 'bogus'

In JSON
-------

JSON lists the bits that are set.  A named bit is its name and an unnamed bit
is its integer position, and a list can mix the two:

.. code-block:: python

    >>> from bacpypes3.json.util import atomic_encode, atomic_decode
    >>> atomic_encode(StatusFlags([1, 0, 1, 0]))
    ['in-alarm', 'overridden']
    >>> atomic_encode(StatusFlags(["in-alarm", 5]))
    ['in-alarm', 5]
    >>> atomic_decode(["in-alarm", 2], StatusFlags)
    <StatusFlags: in-alarm;overridden>

Unlike the Python constructor, the JSON decoder always reads an integer as a
position, so ``[1]`` is bit 1 and ``[0, 1]`` is bits 0 and 1.  No bits set is
``[]``.

In RDF
------

RDF uses an RDF list of the bits that are set.  A named bit is a URI made from
the bit string class and the bit name, like ``bacnet:StatusFlags.in-alarm``,
and an unnamed bit is an integer literal of its position.  No bits set is
``rdf:nil``:

.. code-block:: text

    ( bacnet:StatusFlags.in-alarm 5 )

The length of a value
---------------------

The JSON and RDF lists do not keep the length of a bit string, only which
bits are set.  Decoding pads the value back out to the length of the named
bits, so a class like **StatusFlags** comes back the same, but trailing 0's
past the last named bit are lost.  A plain ``BitString`` has no named bits,
so ``BitString([1, 0, 0])`` encodes as ``[0]`` and decodes as ``[1]``.  This
includes the *bitstring-value* of a trend log record and, in RDF, a bit string
in an *AnyAtomic* value, where the class of the value is not known (JSON
writes an *AnyAtomic* value as its encoded tags, which keep the length).  When
the length matters, use the ``_bitstring_as_bits`` encoding below.

Other encodings
---------------

The ``bacpypes3.json.util`` and ``bacpypes3.rdf.util`` modules each have three
module level flags, and exactly one of them should be set:

.. list-table::
    :header-rows: 1

    * - Flag
      - Encoding
      - Example
    * - ``_bitstring_as_list`` (default)
      - the bits that are set
      - ``["in-alarm", "overridden"]``
    * - ``_bitstring_as_bits``
      - a string of 0's and 1's, which keeps the length
      - ``"1010"``
    * - ``_bitstring_as_str``
      - names joined with semicolons
      - ``"in-alarm;overridden"``
