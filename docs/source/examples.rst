.. _proxybroker-examples:


Examples
========

All examples are also available at `GitHub <https://github.com/29nls/proxybroker/tree/main/examples>`_

.. literalinclude:: ../../examples/basic.py

:download:`Download this example <../../examples/basic.py>`.

.. _proxybroker-examples-find:

---------

.. literalinclude:: ../../examples/find_and_save.py

:download:`Download this example <../../examples/find_and_save.py>`.

---------

.. literalinclude:: ../../examples/find_and_use.py

:download:`Download this example <../../examples/find_and_use.py>`.

---------

.. note::

   This example is experimental. The bundled ``smtp://`` judge is no longer
   accepted on DNS resolution alone, so ``find()`` fails closed until a judge
   that completes a real SMTP probe is supplied.

.. literalinclude:: ../../examples/proxy_smtp_port.py

:download:`Download this example <../../examples/proxy_smtp_port.py>`.

.. _proxybroker-examples-grab:

---------

.. literalinclude:: ../../examples/only_grab.py

:download:`Download this example <../../examples/only_grab.py>`.

.. _proxybroker-examples-server:

---------

.. literalinclude:: ../../examples/proxy_server.py

:download:`Download this example <../../examples/proxy_server.py>`.
