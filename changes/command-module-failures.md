kind: changed

A command module whose `register` is not callable now stops `pi_lab.py` with a blocked message that names the module and exit code 2, instead of an unexplained internal error. A command registered by a module now records its name in the holder record of the host lease, as built-in commands do, so a busy-lease message can name it.
