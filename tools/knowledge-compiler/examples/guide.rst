=====================
Release Smoke Testing
=====================

How to smoke-test a release candidate before promoting it.

Prerequisites
=============

* ``python`` 3.10 or later installed.

Verify the release candidate
============================

Checks that the version string of the candidate is well formed.

.. warning::

   Run this against the candidate build only, never against production.

#. Print the version under test:

   .. code-block:: bash

      python -c "print('version <VERSION>')"

   You should see ``version <VERSION>``.

#. Validate the version format:

   .. code-block:: python

      import re
      assert re.fullmatch(r"\d+\.\d+\.\d+", "<VERSION>"), "bad version"
      print("format ok")

   The command should print ``format ok``.
