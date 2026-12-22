# The laptop program

Watches Kiro sessions, checks them on this machine and sends the results to an Unpack server. Installed with the command shown on
your server's website.

| Command | What it does |
| --- | --- |
| `unpack status` | What it is doing, and what waits to be sent |
| `unpack ai off`, `unpack ai 0.5` | Turn AI review off, or set its daily limit in Kiro credits |
| `unpack ignore owner/name` | Never look at a repository |
| `unpack sync` | Check and send now |
| `unpack login`, `logout`, `start`, `stop`, `uninstall` | As they say |

A repository can decide for everyone with a file `.unpack.yml`: `capture: off` sends nothing, `capture: metadata` sends numbers and
results without any text.

On battery, sessions from before the installation wait until the machine has power. `unpack uninstall` asks first if some results were not sent yet.

Results wait on this machine while the server can't be reached. Passwords and keys are removed before anything is stored or sent.
