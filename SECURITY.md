# Security

## Reporting a problem in installdrill

Use GitHub's private vulnerability reporting: the **Security** tab of this repository, then
**Report a vulnerability**. Please do not open a public issue for it. Only the latest version gets
fixes.

What counts: any way in which a drill sends traffic off the machine, changes something outside its
temporary directory, copies or prints a credential, or reports "held" for a package that arrived.

A weakness in npm, pnpm, uv or pip belongs to the maintainers of that project, not here.

## What the tool promises, and what enforces it

| Promise | macOS | Linux (run in one container, see the README) |
|---|---|---|
| Nothing leaves loopback during a drill | `sandbox-exec` rule, applied by the kernel to every package manager and its children | a network namespace that has only a loopback device |
| Nothing outside the temporary directory is written | `sandbox-exec` rule | redirected home, cache and temporary directories only; the kernel does not enforce it |
| Credentials are not used | settings are copied from a list of known names, the environment is built from nothing, and the usual credential files cannot be read | the same, but the files are not blocked |
| Test packages do nothing but write one marker file | the package source, in `canary.py` | the same |

Before the first install, the tool tries to open a connection to 192.0.2.1, an address reserved for
documentation. On macOS it also tries to write a file outside the temporary directory. If the system
does not refuse, nothing is installed and the exit code is 2. There is no option to skip this.

An outside host is named in the report only if the package manager honours the proxy variables. A
direct connection is refused by the system without a trace that the tool could show.

Each promise has a test in `tests/test_safety.py`.

## Settings and credentials

Only settings that are named in `settings.py` are copied. Registry addresses are replaced, with any
user name and password in them. A value that contains an address or `${VARIABLE}` is not copied. The report
names settings that were left out, but not their values. A name is shown only if it is a known setting,
because any other text could be a pasted credential. The report then says only that there was something
and where, and no check can end as "held". `.pnpmfile.cjs`, `.pnpmfile.mjs`, the `scripts` of your `package.json`
and your build settings are never copied, so they do not run.

**One file of the project does run:** if there is a `.venv/bin/pip` or `venv/bin/pip`, that is the pip
under test. It runs in the sandbox with the temporary home directory. On macOS it cannot read the usual
credential files. On Linux it can, but it cannot send them anywhere. If your `PATH` contains a
directory of the project, such as `node_modules/.bin`, the package managers there are used in the same way.
Do not drill a project whose programs you would not start.

Three commands read your real settings, inside the same sandbox but with your real home directory:
`npm config get globalconfig`, `pip config list` and `uv cache dir`, which shows whether uv can read them. For these, programs of the project are never
used. These are all programs below the outermost directory that looks like part of the same project (it
has a `.git`, a `node_modules` or a settings file, and is not your home directory), and everything in a
`node_modules/.bin`. The output of the three commands stays in memory.

On Linux the tool starts itself again in a namespace. Python is told not to look for modules in the
current directory (`-P`), because that is the project. The same applies if you start it yourself: use the
`installdrill` command, or `python -P -m installdrill`. Plain `python -m` loads modules from the
current directory before this tool can do anything.

## Limits of that control

- **What can be left behind.** After `SIGKILL` the temporary directory stays. After every install the tool ends
  all programs in the process group of the package manager. A program that has moved itself to another group,
  such as a daemon, is not found and runs on, inside the sandbox. It can also write into the
  temporary directory while that is removed, so that a part of it stays.
- **rustup is told not to install anything** (`RUSTUP_AUTO_INSTALL=0`), because pip asks `rustc` for its version. rustup
  before 1.28.1 ignores that. If it then asks for a download, the report names the host and nothing is "held".
- **pnpm 12 is refused.** It creates a lock in `/tmp` whatever `TMPDIR` says. On Linux nothing would stop that write.
  If `package.json` does not name the version, pnpm is started once inside the sandbox to ask for it.
- Programs that already listen on loopback can be reached during a drill. If one of them forwards
  traffic, such as a local proxy, a package manager could use it. The drill does not copy proxy
  settings, so this would take a package manager that finds such a program by itself.
- The sandbox does not block messages to macOS system services that could use the network on behalf of
  a program. None of the tested package managers was seen to do that, and this was not studied further.
- On Linux, a system that resolves names through a Unix socket could still send a name lookup.
- The package managers under test run with your permissions apart from these rules. The drill does not
  protect you from a package manager that is itself malicious.
- The report contains names of settings and private npm scopes. Read it before you publish it.
