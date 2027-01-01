# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui src/private-process-supervisor.py.

Bound a timed command's private session while retaining its leader identity.
The caller supervises this process in its own session; no daemon or subreaper.
"""

import argparse
from contextlib import contextmanager, suppress
import errno
import os
from pathlib import Path
import select
import signal
import sys
import time


POLL_INTERVAL = 0.02
SHUTDOWN_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def process_stat(path: Path) -> list[str]:
    """Decode identity fields independently of locale and arbitrary comm bytes."""
    # Linux truncates comm at a byte boundary, including inside UTF-8. Its
    # uninterpreted bytes do not make the following ASCII identity unreadable.
    record = path.read_text(encoding='ascii', errors='surrogateescape', newline='')
    if not record.startswith(f'{path.parent.name} (') or not record.endswith('\n'):
        raise OSError('incomplete process identity')
    return record.rsplit(') ', 1)[1].split()


def process_paths() -> list[Path]:
    """An explicit directory scan must fail, rather than silently match nothing."""
    paths = [entry / 'stat' for entry in Path('/proc').iterdir()
             if entry.name.isdecimal()]
    if Path(f'/proc/{os.getpid()}/stat') not in paths:
        raise OSError('incomplete process inventory')
    return paths


def process_quiescent(pid: int | str, start: int | str) -> bool:
    """A zombie thread-group leader can still have running sibling threads."""
    previous = None
    for attempt in (0, 1):
        fields = process_stat(Path(f'/proc/{pid}/stat'))
        if not fields[19].isdecimal() or fields[19] != str(start) or fields[0] not in ('Z', 'X'):
            return False
        tasks = set()
        for task in Path(f'/proc/{pid}/task').iterdir():
            row = process_stat(task / 'stat')
            if row[0] not in ('Z', 'X') or not row[19].isdecimal():
                return False
            tasks.add((task.name, row[19]))
        if not tasks or (attempt and tasks != previous):
            return False
        previous = tasks
    return True


def session_alive(session: int) -> bool:
    """Presence is independent of signaling authority and wait-status ownership."""
    previous = None
    try:
        for observation in range(2):
            members = set()
            for path in process_paths():
                try:
                    fields = process_stat(path)
                except FileNotFoundError:
                    continue
                if not fields[3].isdecimal() or not fields[19].isdecimal():
                    return True
                if int(fields[3]) == session:
                    if not process_quiescent(path.parent.name, fields[19]):
                        return True
                    members.add((path, fields[19]))
            if observation and members != previous:
                return True
            previous = members
    except (OSError, ValueError, IndexError):
        # An inaccessible root/task inventory is not an empty session.
        return True
    return False


def signal_starting_child(pid: int, number: int) -> bool:
    """Signal our unreaped child before its session is confirmed."""
    sent = False
    with suppress(OSError):
        descriptor = os.pidfd_open(pid)
        try:
            signal.pidfd_send_signal(descriptor, number)
            # A late close failure cannot undo an accepted request.
            sent = True
        finally:
            os.close(descriptor)
    return sent


def signal_session(session: int, number: int, *, skip_leader: bool = False) -> bool:
    """Report any accepted send to this pinned SID, without inferring exit."""
    try:
        paths = process_paths()
    except OSError:
        return False
    sent = False
    sid = str(session)
    for path in paths:
        if skip_leader and path.parent.name == sid:
            continue
        descriptor = None
        try:
            fields = process_stat(path)
            if fields[3] != sid or not fields[19].isdecimal():
                continue
            # The SID anchor does not pin each member's numeric PID. Acquire
            # the signal handle before revalidating its observed membership.
            descriptor = os.pidfd_open(int(path.parent.name))
            current = process_stat(path)
            # Both fields must still match the validated decimal strings.
            if current[19] == fields[19] and current[3] == sid:
                signal.pidfd_send_signal(descriptor, number)
                sent = True
        except (AttributeError, OSError, ValueError, IndexError):
            # Failure grants neither disappearance nor cleanup permission.
            continue
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    # A late close failure cannot undo an accepted signal or
                    # cancel delivery to other members. Never retry this fd.
                    pass
    return sent


@contextmanager
def probe_cleanup(phase, release):
    """Keep the first OS failure and propagate an interruption during cleanup."""
    try:
        yield
    except BaseException as primary:
        try:
            release()
        except OSError:
            primary.add_note(f'capability probe {phase} failed')
        except KeyboardInterrupt as interrupt:
            # A pending SIGINT may run as the mask is restored. Its CLI traceback
            # must not print the preceding probe exception or private context.
            raise interrupt from None
        raise
    else:
        release()


def check_capabilities() -> None:
    """Check supervision prerequisites before starting work."""
    # SIG_IGN permits automatic collection. A competing handler could also
    # release the PID before this single-threaded supervisor retires it.
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise ChildProcessError(errno.ECHILD, 'exclusive child collection is unavailable')
    for module, names in ((os, ('pidfd_open', 'waitid', 'WNOWAIT', 'WEXITED',
                               'WSTOPPED', 'waitstatus_to_exitcode')),
                          (signal, ('pidfd_send_signal', 'pthread_sigmask'))):
        if any(not hasattr(module, name) for name in names):
            raise OSError('required process supervision API is unavailable')
    check_admission_inventory()
    probe_owned_child()


def check_admission_inventory() -> None:
    """Check visible process identities and our own task files."""
    # Session closure needs every visible process identity. Reject an already
    # unreadable inventory before starting work that we could never retire.
    for path in process_paths():
        for attempt in (0, 1):
            try:
                fields = process_stat(path)
            except FileNotFoundError:
                break
            except ProcessLookupError:
                if attempt:
                    raise
                continue
            if fields[3].isdecimal() and fields[19].isdecimal():
                break
            # Concurrent reap can leave do_task_stat's identity sentinels.
            # State was sampled earlier and need not yet be X. Like ESRCH,
            # this permits only one fresh read, never an absence decision.
            if (not attempt and fields[0] in ('R', 'S', 'D', 'T', 't', 'X', 'Z', 'P', 'I')
                    and fields[1:4] == ['0', '-1', '-1'] and fields[19].isdecimal()):
                continue
            raise ValueError('invalid process identity')
    own = Path(f'/proc/{os.getpid()}/task/{os.getpid()}')
    process_stat(own / 'stat')
    (own / 'children').read_text()


def retire_probe_child(pid: int) -> None:
    """Stop and reap the disposable probe while we still own its PID."""
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as primary:
        # The pidfd path may already have observed exit without
        # reaping. A failed kill cannot justify a blocking wait.
        try:
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            primary.add_note('capability probe nonblocking reap failed')
        raise
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        # ECHILD ends our ownership. Never look up that PID again.
        raise
    except OSError as primary:
        # WNOWAIT may have left an exit available. Make one consuming
        # attempt without blocking or turning failed admission into success.
        try:
            event = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG)
        except OSError:
            event = None
        if event is None or event.si_pid != pid:
            primary.add_note('capability probe collection unconfirmed')
        raise


def probe_owned_child() -> None:
    """Probe pidfds, signals and collection on our disposable child."""
    descriptor = None
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, SHUTDOWN_SIGNALS)
    pid = None

    def restore_mask():
        if pid != 0:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    with probe_cleanup('mask restore', restore_mask):
        pid = os.fork()
        if pid == 0:
            # This disposable probe never opens media or runtime resources.
            try:
                time.sleep(2)
            except BaseException:
                os._exit(1)
            os._exit(0)

        owned = True

        def observe_child(extra_options: int = 0):
            # Always include exit and never reap. Retirement owns collection.
            nonlocal owned
            try:
                return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | extra_options)
            except ChildProcessError:
                # Even a non-consuming wait can report lost ownership.
                owned = False
                raise

        def close_descriptor():
            if descriptor is not None:
                os.close(descriptor)

        def retire_child():
            if owned:
                retire_probe_child(pid)

        with probe_cleanup('pidfd close', close_descriptor), probe_cleanup('child retirement', retire_child):
            descriptor = os.pidfd_open(pid)
            signal.pidfd_send_signal(descriptor, 0)
            signal.pidfd_send_signal(descriptor, signal.SIGSTOP)
            # The probe can exit before STOP takes effect. Observe that exit
            # without reaping it and reject it instead of awaiting a later stop.
            stopped = observe_child(os.WSTOPPED)
            if stopped is None or stopped.si_code != os.CLD_STOPPED:
                raise OSError('unable to observe the supervision probe stop')
            if observe_child(os.WNOHANG) is not None:
                raise OSError('the stopped supervision probe unexpectedly exited')
            signal.pidfd_send_signal(descriptor, signal.SIGCONT)
            signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            if observe_child() is None:
                raise OSError('unable to retain the supervision probe status')


def report_supervision_error(error: Exception, *, after_fork: bool) -> None:
    """Expose a bounded failure category, never exception text or private data."""
    kinds = (PermissionError, ProcessLookupError, FileNotFoundError,
             UnicodeDecodeError, AttributeError, IndexError, ValueError, OSError)
    kind = next((known.__name__ for known in kinds if isinstance(error, known)), 'unknown')
    number = getattr(error, 'errno', None)
    if type(number) is not int or not 1 <= number <= 4095:
        number = 'none'
    stream = sys.stderr
    if stream is None:
        return
    reason = ('process supervision failed. The command may have run.' if after_fork
              else 'required Linux process supervision capabilities are unavailable.')
    message = f'Error: {reason} cause={kind} errno={number}\n'
    try:
        if stream is sys.__stderr__:
            # A buffered write to a broken pipe can turn status 69 into 120
            # when Python retries the flush during interpreter shutdown.
            os.write(stream.fileno(), message.encode('ascii'))
        else:
            stream.write(message)
    except (OSError, ValueError):
        return


def collect_exit_status(pid: int) -> int:
    """Reap the quiescent session leader. A missing child has no status."""
    try:
        _, status = os.waitpid(pid, 0)
    except ChildProcessError:
        # No owned child remains. Never try another lookup after ECHILD.
        raise
    except OSError as primary:
        # The earlier WNOWAIT observations did not consume this child.
        # Try one consuming wait for this PID only, never another signal.
        try:
            event = os.waitid(os.P_PID, pid, os.WEXITED)
        except (AttributeError, OSError):
            raise primary from None
        if event is not None and event.si_pid == pid:
            if event.si_code == os.CLD_EXITED:
                return event.si_status
            if event.si_code in (os.CLD_KILLED, os.CLD_DUMPED):
                return 128 + event.si_status
        raise
    result = os.waitstatus_to_exitcode(status)
    return result if result >= 0 else 128 - result


def capability_status() -> int:
    try:
        check_capabilities()
    except (AttributeError, OSError, ValueError, IndexError) as error:
        report_supervision_error(error, after_fork=False)
        return 69
    return 0


def exec_private_session(command: list[str] | tuple[str, ...], owner: int,
                         signals: tuple[signal.Signals, ...], old_mask: set[signal.Signals | int]) -> None:
    """Replace the forked child or exit with status 127. Never return to the parent loop."""
    try:
        for number in (*signals, signal.SIGPIPE, signal.SIGCONT):
            signal.signal(number, signal.SIG_DFL)
        os.setsid()
        if os.getppid() != owner:
            os._exit(127)
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        os.execvp(command[0], command)
    except OSError:
        os._exit(127)


def child_still_starting(pid: int) -> bool:
    """An unreadable pinned child may still be waiting to call setsid."""
    try:
        fields = process_stat(Path(f'/proc/{pid}/stat'))
        return fields[3] != str(pid) and fields[0] not in ('Z', 'X')
    except (OSError, ValueError, IndexError):
        return True


def session_can_be_collected(session: int, *, exit_confirmed: bool) -> bool:
    """Even an observed leader exit cannot release a session with live members."""
    if session_alive(session):
        return False
    if exit_confirmed:
        return True
    # Without a wait event, verify the pinned child and all its threads.
    try:
        fields = process_stat(Path(f'/proc/{session}/stat'))
        return process_quiescent(session, fields[19])
    except (OSError, ValueError, IndexError):
        return False


def pause_before_poll(delay: float = POLL_INTERVAL) -> None:
    try:
        time.sleep(delay)
    except OSError:
        # A delay is only pacing. Keep the child and monotonic deadlines
        # even if both kernel waits fail. Never sleep on a borrowed fd.
        with suppress(OSError):
            select.select([], [], [], delay)


class _SessionShutdown:
    """Remember cancellation and escalation for one command without retaining its PID."""

    __slots__ = ('grace', 'requested', 'pending', 'force_requested',
                 'escalation', 'timed_out', 'queued', 'kill_sent')

    def __init__(self, grace: float) -> None:
        self.grace = grace
        self.requested = 0
        self.pending = False
        self.force_requested = False
        self.escalation: float | None = None
        self.timed_out = False
        self.queued: int | None = None
        self.kill_sent = False

    def remember(self, number: int, _frame) -> None:
        if not self.requested:
            self.requested = number
        self.pending = True

    def force(self, _number, _frame) -> None:
        if self.requested:
            self.force_requested = True

    def deliver(self, pid: int, now: float, deadline: float, *, starting: bool, handoff: bool) -> None:
        """Deliver a pending request, timeout or escalation without extending the first grace period."""
        delivery = None
        skip_leader = False
        if self.pending:
            delivery = self.requested
            # A request received during delivery needs another pass.
            self.pending = False
            if self.escalation is None:
                self.escalation = now + self.grace
        elif self.escalation is None and now >= deadline:
            self.timed_out = True
            delivery = signal.SIGTERM
            self.escalation = now + self.grace
        elif handoff:
            # Descendants may have appeared after our pre-setsid sample.
            # Include the leader only if the direct request did not reach it.
            delivery = self.requested or signal.SIGTERM
            skip_leader = self.queued == delivery
        if self.escalation is not None and (now >= self.escalation or self.force_requested):
            delivery = signal.SIGKILL
            skip_leader = False
        if delivery is None:
            return
        if starting:
            # The child can complete setsid concurrently. Keep the original
            # grace and check the whole session even after an early exit.
            sent = signal_starting_child(pid, delivery)
            if sent:
                self.queued = delivery
        else:
            sent = signal_session(pid, delivery, skip_leader=skip_leader)
        if sent and delivery == signal.SIGKILL:
            self.kill_sent = True


def wait_until_collectible(pid: int, deadline: float, shutdown: _SessionShutdown) -> None:
    """Keep the leader pinned and supervise the session until it can be reaped."""
    starting = True
    while True:
        # WNOWAIT pins the direct child's PID even after early leader exit.
        # A pinned session leader authenticates signaling its private session;
        # numeric SID membership alone is never signaling authority here.
        try:
            exit_confirmed = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        except (AttributeError, OSError):
            # A capability can fail after admission. Do not abandon the private
            # SID or its resources. Retry observation while retaining our child.
            exit_confirmed = False
        else:
            # A running child can only postpone the census. Always scan
            # on handoff, cancellation, expiry and before collection.
            if not exit_confirmed and not starting and shutdown.escalation is None:
                remaining = deadline - time.monotonic()
                if remaining > 0 and not shutdown.pending:
                    pause_before_poll(min(POLL_INTERVAL, remaining))
                    continue
        handoff = False
        if starting and (exit_confirmed or not child_still_starting(pid)):
            starting = False
            handoff = shutdown.escalation is not None
        if not starting and session_can_be_collected(pid, exit_confirmed=exit_confirmed):
            return
        shutdown.deliver(pid, time.monotonic(), deadline, starting=starting, handoff=handoff)
        # If KILL cannot stop an uninterruptible consumer, stay alive and keep
        # inherited resource reservations. Returning would authorize cleanup.
        pause_before_poll()


def supervise(command: list[str] | tuple[str, ...], seconds: float, grace: float) -> int:
    if status := capability_status():
        return status
    shutdown = _SessionShutdown(grace)
    for number in SHUTDOWN_SIGNALS:
        signal.signal(number, shutdown.remember)
    # Outer supervisors escalate a non-leaf with CONT, which cannot kill an
    # ordinary waiting parent. Duplicate graceful delivery from GUI and engine
    # must not shorten the command's TERM grace period.
    signal.signal(signal.SIGCONT, shutdown.force)
    # The child keeps these signals blocked until its dispositions and SID
    # are ready. The parent must remain cancellable during registration.
    owner = os.getpid()
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SHUTDOWN_SIGNALS)
    try:
        pid = os.fork()
    except OSError as primary:
        # A request queued during fork runs its handler on mask restoration.
        # No child exists to reap, but cancellation keeps its usual priority.
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        except OSError:
            primary.add_note('signal mask restoration failed after fork refusal')
        if shutdown.requested:
            return 128 + shutdown.requested
        raise
    if pid == 0:
        exec_private_session(command, owner, SHUTDOWN_SIGNALS, old_mask)
    mask_failure = None
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
    except OSError as error:
        # The command already owns resources. Start ordinary TERM/grace/KILL
        # retirement now and report the failure only after collecting it.
        mask_failure = error
    deadline = time.monotonic() + (0 if mask_failure is not None else seconds)
    wait_until_collectible(pid, deadline, shutdown)

    try:
        result = collect_exit_status(pid)
    except OSError as error:
        if mask_failure is None:
            report_supervision_error(error, after_fork=True)
        result = 69
    if shutdown.requested:
        return 128 + shutdown.requested
    if mask_failure is not None:
        report_supervision_error(mask_failure, after_fork=True)
        return 69
    if shutdown.timed_out:
        return 137 if shutdown.kill_sent else 124
    return result


def main() -> int:
    if sys.argv[1:] == ['--check-capabilities']:
        return capability_status()
    parser = argparse.ArgumentParser()
    parser.add_argument('--timeout', type=float, required=True)
    parser.add_argument('--grace', type=float, required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or not command[0] or not (0 < args.timeout < 86400 and 0 < args.grace <= 60):
        parser.error('a bounded positive timeout, grace and command are required')
    return supervise(command, args.timeout, args.grace)


if __name__ == '__main__':
    sys.exit(main())
