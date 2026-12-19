kind: changed

A command module whose `register` is not callable now stops `pi_lab.py` with a blocked message that names the module and exit code 2, instead of an unexplained internal error. `main()` now sets the name of a command registered by a module before its handler runs, as it does for built-in commands; the name reaches the holder record of the host lease only if the handler takes the lease through `resources.admission_lock`.
