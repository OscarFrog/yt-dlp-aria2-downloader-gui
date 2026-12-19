// SPDX-License-Identifier: MIT
//! Kernel-bound group membership, memory inspections and nonterminal exit observations.
use crate::linux::{
    Dir, EIO, Fault, GroupStatRead, MembershipRead, PidEvent, PidFd, Result, Row, checked,
};
use std::cell::Cell;
use std::collections::{BTreeMap, BTreeSet};

type Identity = (u32, u64);
pub type Census = BTreeMap<u32, Row>;
const MEMORY_MAX: usize = 8 * 1024 * 1024;

pub fn snapshot(root: &Dir) -> Result<Census> {
    let mut rows = Census::new();
    for pid in root.ids()? {
        let row = snapshot_row(
            pid,
            read_stat(root, pid, None, |dir| dir.read_row(Some(pid))),
            || root.id(pid, "group_open").and_then(Dir::close),
        )?;
        if let Some(row) = row {
            rows.insert(pid, row);
        }
    }
    if !rows.contains_key(&std::process::id()) {
        return Err(Fault::new("inventory_incomplete", EIO));
    }
    Ok(rows)
}
// A missing read is confirmed only by a clean second disappearance. A
// successful reopen still means that the original observation is missing.
fn confirm_disappearance(mut first: Fault, confirm: impl FnOnce() -> Result<()>) -> Result<()> {
    if first.vanished() {
        match confirm() {
            Err(second) if second.vanished() => return Ok(()),
            Err(second) => first.secondary_close |= second.secondary_close || second.op == "close",
            Ok(()) => (),
        }
    }
    Err(first)
}

// Only a positive exit observation on the bound parent's pidfd excuses a
// missing child inventory. A failed repoll cannot replace that inventory fault.
fn descendant_inventory(
    children: Result<BTreeSet<u32>>,
    exited: impl FnOnce() -> Result<bool>,
) -> Result<Option<BTreeSet<u32>>> {
    match children {
        Ok(candidates) => Ok(Some(candidates)),
        Err(mut first) if first.vanished() => match exited() {
            Ok(true) => Ok(None),
            Ok(false) => Err(first),
            Err(later) => {
                first.descendant_repoll_errno = Some(later.errno);
                Err(first)
            }
        },
        Err(first) => Err(first),
    }
}

// Only a successful second census can confirm removal. Once bound, a candidate
// owns both its procfs directory and pidfd until admission or checked release.
fn confirm_leaf_member<T>(
    candidate: Result<T>,
    present: impl FnOnce() -> Result<bool>,
    release: impl FnOnce(T) -> Result<()>,
) -> Result<Option<T>> {
    match candidate {
        Ok(group) => match present() {
            Ok(true) => Ok(Some(group)),
            Ok(false) => release(group).map(|()| None),
            Err(mut read) => {
                let released = release(group);
                read.membership = Some(MembershipRead::from_fault(
                    "confirm-bound",
                    &read,
                    released.as_ref().err(),
                ));
                checked(Err(read), released)
            }
        },
        Err(mut first) if first.vanished() => match present() {
            Ok(false) => Ok(None),
            Ok(true) => Err(first),
            Err(read) => {
                first.membership = Some(MembershipRead::from_fault("confirm-missing", &read, None));
                first.secondary_close |= read.secondary_close || read.op == "close";
                Err(first)
            }
        },
        Err(first) => Err(first),
    }
}

#[cfg(test)]
pub(super) fn check_leaf_member(root: &Dir, pid: u32, before_read: impl Fn()) -> Result<()> {
    Group::leaf_member(root, pid, |dir, candidate, read| {
        before_read();
        dir.registered_row(candidate, read)
    })
    .and_then(Group::close)
}

// A bound group transfers to the session only on a positive admission.
fn retain_bound_group<T>(
    candidate: T,
    authorized: Result<bool>,
    release: impl FnOnce(T) -> Result<()>,
) -> Result<Option<T>> {
    match authorized {
        Ok(true) => Ok(Some(candidate)),
        other => checked(other.map(|_| None), release(candidate)),
    }
}

fn snapshot_row(
    pid: u32,
    row: Result<Row>,
    mut reopen: impl FnMut() -> Result<()>,
) -> Result<Option<Row>> {
    match row {
        Ok(row) => Ok(Some(row)),
        Err(mut first)
            if first.op == "snapshot_group_sentinel"
                && first.errno == EIO
                && !first.secondary_close =>
        {
            // The rejected stat supplies no absence evidence. Require both
            // fresh lookups of this PID under the same procfs root to fail
            // with ENOENT, as for a PID missing from the very first open.
            for _ in 0..2 {
                match reopen() {
                    Err(next)
                        if next.op == "group_open"
                            && next.errno == crate::linux::ENOENT
                            && !next.secondary_close =>
                    {
                        continue;
                    }
                    Err(next) => {
                        first.secondary_close |= next.op == "close" || next.secondary_close;
                    }
                    Ok(()) => (),
                }
                return Err(first.at(pid, pid, 0));
            }
            Ok(None)
        }
        Err(first) => confirm_disappearance(first, reopen)
            .map(|()| None)
            .map_err(|e| e.at(pid, pid, 0)),
    }
}

pub fn stat(root: &Dir, pid: u32, tid: Option<u32>) -> Result<Row> {
    read_stat(root, pid, tid, Dir::row)
}
fn read_stat(
    root: &Dir,
    pid: u32,
    tid: Option<u32>,
    leader: impl FnOnce(&Dir) -> Result<Row>,
) -> Result<Row> {
    let group = root.id(pid, "group_open")?;
    let r = match tid {
        None => leader(&group),
        Some(tid) => (|| {
            let tasks = group.dir(c"task", "inventory")?;
            let result = (|| {
                let dir = tasks.id(tid, "thread_open")?;
                checked(dir.row(), dir.close())
            })();
            checked(result, tasks.close())
        })(),
    };
    checked(r, group.close()).and_then(|r| {
        if r.pid == tid.unwrap_or(pid) {
            Ok(r)
        } else {
            Err(Fault::new("identity", EIO))
        }
    })
}
#[derive(Clone, Copy)]
pub struct EngineQuery<'a> {
    pub script: &'a [u8],
    pub admitted: Option<&'a [u8]>,
}
#[derive(Clone, Copy)]
enum Field<'a> {
    Marker(&'a [u8]),
    Arguments(&'a Cell<bool>, Option<EngineQuery<'a>>),
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum LeaderProbe {
    Marker,
    Arguments,
    CgroupArguments,
}

#[derive(Debug)]
struct Seen {
    nonempty: bool,
    found: bool,
    external: bool,
    result_match: Option<bool>,
}

impl Field<'_> {
    fn read(self, dir: &Dir) -> Result<Seen> {
        match self {
            Self::Marker(marker) => {
                let bytes = dir.read(c"environ", "environ_open", "environ_read", MEMORY_MAX)?;
                let found = bytes.split(|b| *b == 0).any(|item| item == marker);
                let external = found
                    && bytes
                        .split(|b| *b == 0)
                        .any(|item| item == b"YTDLP_QUALIFICATION_EXTERNAL=1");
                Ok(Seen {
                    nonempty: !bytes.is_empty(),
                    found,
                    external,
                    result_match: None,
                })
            }
            Self::Arguments(positive, engine) => {
                // The common case fits this first buffer. A short read still
                // requires a real EOF, even if the bound process has exited.
                let mut bytes = Vec::with_capacity(4096);
                let result = dir.cmdline(&mut bytes, MEMORY_MAX);
                observe_arguments(&bytes, result, positive, engine)
            }
        }
    }
}

// A prefix can establish exposure. Only a complete read establishes its absence.
fn observe_arguments(
    bytes: &[u8],
    result: Result<()>,
    positive: &Cell<bool>,
    engine: Option<EngineQuery<'_>>,
) -> Result<Seen> {
    let found = bytes.windows(7).any(|v| v.eq_ignore_ascii_case(b"http://"))
        || bytes
            .windows(8)
            .any(|v| v.eq_ignore_ascii_case(b"https://"));
    positive.set(positive.get() || found);
    result?;
    // The GUI starts the script as a Bash session leader. Its setsid wrapper
    // carries all of the future command's arguments before exec as well.
    let result_match = match engine {
        Some(query) => engine_result(bytes, query)?,
        None => None,
    };
    Ok(Seen {
        nonempty: !bytes.is_empty(),
        found,
        external: false,
        result_match,
    })
}

// The fixed prefix is assembled by the GUI before any profile-specific options.
// An incomplete read or a missing operand cannot authenticate a publication.
fn engine_result(bytes: &[u8], query: EngineQuery<'_>) -> Result<Option<bool>> {
    let mut argv = bytes.split(|&v| v == 0);
    if !matches!(argv.next(), Some(b"bash" | b"/usr/bin/bash" | b"/bin/bash"))
        || argv.next() != Some(query.script)
        || argv.next() != Some(b"--output-dir")
        || !argv.next().is_some_and(|v| !v.is_empty())
        || argv.next() != Some(b"--machine-progress")
        || argv.next() != Some(b"--result-file")
    {
        return Ok(None);
    }
    let operand = argv
        .next()
        .filter(|v| !v.is_empty())
        .ok_or_else(|| Fault::new("result_argv", EIO))?;
    if !bytes.ends_with(&[0])
        || argv.next() != Some(b"--url-file")
        || !argv.next().is_some_and(|v| !v.is_empty())
        || argv.any(|v| v == b"--result-file")
    {
        return Err(Fault::new("result_argv", EIO));
    }
    Ok(Some(query.admitted == Some(operand)))
}

// Only a disappearance at the named operation may use an authenticated
// exit proof. One live-generation recheck is shared by the whole sample.
fn recheck<T>(
    mut first: Fault,
    operations: &[&str],
    retried: &Cell<bool>,
    ended: impl Fn() -> Result<bool>,
    read: impl FnOnce() -> Result<T>,
) -> Result<Option<T>> {
    let eligible = |e: &Fault| e.vanished() && !e.secondary_close && operations.contains(&e.op);
    if !eligible(&first) {
        return Err(first);
    }
    match ended() {
        Ok(true) => return Ok(None),
        Ok(false) if !retried.replace(true) => (),
        Ok(false) => return Err(first),
        Err(e) => {
            first.secondary_close |= e.secondary_close || e.op == "close";
            return Err(first);
        }
    }
    match read() {
        Ok(value) => Ok(Some(value)),
        Err(e) if eligible(&e) => match ended() {
            Ok(true) => Ok(None),
            Ok(false) => Err(first),
            Err(last) => {
                first.secondary_close |= last.secondary_close || last.op == "close";
                Err(first)
            }
        },
        Err(e) => {
            first.secondary_close |= e.secondary_close || e.op == "close";
            Err(first)
        }
    }
}

struct Group {
    dir: Dir,
    fd: PidFd,
    key: Identity,
    source: &'static str,
    external: bool,
    url_observed: Cell<bool>,
}
#[derive(Clone, Copy)]
enum State {
    Live(Row),
    Exiting(Row),
    LeaderZombie(Row),
    Terminated,
    Gone,
}
impl Group {
    fn bind(root: &Dir, row: Row, source: &'static str) -> Result<Self> {
        let dir = root.id(row.pid, "group_open")?;
        Self::from_dir(dir, row, source, |dir, _| dir.row(), Self::release_fds)
    }
    fn leaf_member(
        root: &Dir,
        pid: u32,
        row_for_pid: impl Fn(&Dir, u32, GroupStatRead) -> Result<Row>,
    ) -> Result<Self> {
        // The original three reads retain their order and the expected numeric PID.
        let read = |dir: &Dir, stage| row_for_pid(dir, pid, stage);
        let row = read_stat(root, pid, None, |dir| read(dir, GroupStatRead::Initial))?;
        let dir = root.id(pid, "group_open")?;
        Self::from_dir(dir, row, "registered", read, Self::release_fds)
    }
    fn from_dir(
        dir: Dir,
        row: Row,
        source: &'static str,
        read: impl Fn(&Dir, GroupStatRead) -> Result<Row>,
        release: impl FnOnce(Dir, Option<PidFd>) -> Result<()>,
    ) -> Result<Self> {
        let confirm = |stage| {
            let sampled = read(&dir, stage)?;
            if (row.pid, row.start) != (sampled.pid, sampled.start) {
                return Err(Fault::new("identity", EIO));
            }
            Ok(())
        };
        let fd =
            match confirm(GroupStatRead::BeforePidfd).and_then(|()| PidFd::bind(row.pid, false)) {
                Ok(fd) => fd,
                Err(first) => return checked(Err(first), release(dir, None)),
            };
        if let Err(first) = confirm(GroupStatRead::AfterPidfd) {
            return checked(Err(first), release(dir, Some(fd)));
        }
        Ok(Self {
            dir,
            fd,
            key: (row.pid, row.start),
            source,
            external: false,
            url_observed: Cell::new(false),
        })
    }
    fn row(&self) -> Result<Row> {
        let r = self.dir.row()?;
        if self.key != (r.pid, r.start) {
            return Err(Fault::new("identity", EIO));
        }
        Ok(r)
    }
    fn exit_state(&self) -> Result<Option<State>> {
        // Group pidfds become readable only after the last thread exits.
        // HUP distinguishes removal; neither event supplies a wait status.
        Ok(match self.fd.event()? {
            PidEvent::Running => None,
            PidEvent::Exited => Some(State::Terminated),
            PidEvent::HungUp => Some(State::Gone),
        })
    }
    fn release_fds(dir: Dir, fd: Option<PidFd>) -> Result<()> {
        checked(dir.close(), fd.map_or(Ok(()), PidFd::close))
    }
    fn close(self) -> Result<()> {
        Self::release_fds(self.dir, Some(self.fd))
    }

    fn children(&self) -> Result<BTreeSet<u32>> {
        let tasks = self.dir.dir(c"task", "inventory")?;
        let result = (|| {
            let mut children = BTreeSet::new();
            for tid in tasks.ids()? {
                let task = match tasks.id(tid, "thread_open") {
                    Err(e) if e.vanished() => continue,
                    other => other?,
                };
                let data = checked(
                    task.read(c"children", "inventory", "inventory", MEMORY_MAX),
                    task.close(),
                );
                let bytes = match data {
                    Err(e) if e.vanished() && !e.secondary_close => continue,
                    other => other?,
                };
                let text = std::str::from_utf8(&bytes).map_err(|_| Fault::new("inventory", EIO))?;
                for word in text.split_whitespace() {
                    children.insert(word.parse().map_err(|_| Fault::new("inventory", EIO))?);
                }
            }
            Ok(children)
        })();
        checked(result, tasks.close())
    }
    fn task_exited(&self, thread: Option<&PidFd>) -> Result<bool> {
        if self.fd.ready()? {
            return Ok(true);
        }
        if let Some(fd) = thread {
            return fd.ready();
        }
        // A zombie leader can no longer supply argv while its group lives.
        match self.row() {
            Ok(row) => Ok(row.zombie()),
            Err(e) if e.vanished() && !e.secondary_close => self.fd.ready(),
            Err(e) => Err(e),
        }
    }

    // Called only with a directory and references already bound to the sampled
    // generation. A missing command line is never a negative URL observation.
    fn after_open_error(
        &self,
        first: Fault,
        task: &Dir,
        sampled: Row,
        thread: Option<&PidFd>,
        retried: &Cell<bool>,
        result_engine: Option<EngineQuery<'_>>,
    ) -> Result<Option<Seen>> {
        if first.op != "cmdline_open"
            || (thread.is_none() && self.key != (sampled.pid, sampled.start))
        {
            return Err(first);
        }
        let reevaluate = || {
            let current = task.row()?;
            if (current.pid, current.start) != (sampled.pid, sampled.start) {
                return Err(Fault::new("identity", EIO));
            }
            if thread.is_some() {
                task.thread_membership(self.key.0, sampled.pid)?;
            }
            Field::Arguments(&self.url_observed, result_engine).read(task)
        };
        recheck(
            first,
            &["cmdline_open", "stat", "status"],
            retried,
            || self.task_exited(thread),
            reevaluate,
        )
    }

    fn inspect(
        &self,
        result_engine: Option<EngineQuery<'_>>,
        field: impl FnMut(&Dir) -> Result<Seen>,
    ) -> Result<(State, Option<Seen>, bool)> {
        self.inspect_with_leader_row(result_engine, || self.row(), LeaderProbe::Arguments, field)
    }

    fn inspect_marker(&self, marker: &[u8]) -> Result<(State, Option<Seen>, bool)> {
        self.inspect_with_leader_row(
            None,
            || self.row(),
            LeaderProbe::Marker,
            |dir| Field::Marker(marker).read(dir),
        )
    }

    fn sample_arguments(
        &self,
        engine: Option<EngineQuery<'_>>,
        leaf: Option<&str>,
        leader_row: impl FnMut() -> Result<Row>,
    ) -> Result<(State, Option<Seen>, bool)> {
        let read = |dir: &Dir| Field::Arguments(&self.url_observed, engine).read(dir);
        if leaf.is_some() {
            self.inspect_with_leader_row(engine, leader_row, LeaderProbe::CgroupArguments, read)
        } else {
            self.inspect(engine, read)
        }
    }

    // The pinned directory and group pidfd already identify this generation.
    // Read privacy evidence before stat can race exit. No bytes or engine
    // projection from this read survive a sample.
    fn early_arguments(
        &self,
        retried: &Cell<bool>,
        missed: &mut Option<Fault>,
        read: impl Fn() -> Result<Seen>,
    ) -> Result<Option<Seen>> {
        let seen = match read() {
            Ok(seen) => Some(seen),
            Err(first) => {
                let mut first = first.at(self.key.0, self.key.0, self.key.1);
                if let Some(read) = &mut first.cmdline {
                    read.pidfd = self.fd.event().ok();
                }
                let recovered = recheck(
                    first.clone(),
                    &["cmdline_open"],
                    retried,
                    || self.task_exited(None),
                    read,
                )?;
                if recovered.is_none() {
                    *missed = Some(first);
                }
                recovered
            }
        };
        // A zombie leader may have an empty cmdline and live siblings.
        Ok(seen.filter(|s| s.nonempty))
    }

    fn inspect_with_leader_row(
        &self,
        result_engine: Option<EngineQuery<'_>>,
        mut leader_row: impl FnMut() -> Result<Row>,
        probe: LeaderProbe,
        mut field: impl FnMut(&Dir) -> Result<Seen>,
    ) -> Result<(State, Option<Seen>, bool)> {
        if let Some(state) = self.exit_state()? {
            return Ok((state, None, false));
        }
        let mut missed = None;
        let retried = Cell::new(false);
        let mut early = if probe == LeaderProbe::CgroupArguments {
            self.early_arguments(&retried, &mut missed, || {
                Field::Arguments(&self.url_observed, None).read(&self.dir)
            })?
        } else {
            None
        };
        let mut observe = |missed: &mut Option<Fault>| {
            self.inspect_live(
                leader_row()?,
                early.take(),
                |dir: &Dir, row: Row, fd: Option<&PidFd>| -> Result<Option<Seen>> {
                    match field(dir) {
                        Ok(seen) => Ok(Some(seen)),
                        Err(e) => {
                            let mut e = e.at(self.key.0, row.pid, self.key.1);
                            e.task_start = row.start;
                            if let Some(read) = &mut e.cmdline {
                                // Diagnostic only: this poll cannot turn failed argv into EOF.
                                read.record_sample(row);
                                read.pidfd = fd.unwrap_or(&self.fd).event().ok();
                            }
                            let available = self.after_open_error(
                                e.clone(),
                                dir,
                                row,
                                fd,
                                &retried,
                                result_engine,
                            )?;
                            if available.is_none() {
                                missed.get_or_insert(e);
                            }
                            Ok(available)
                        }
                    }
                },
            )
        };
        let observed = match observe(&mut missed) {
            Err(first) if missed.is_none() => {
                // After any early read, leader stat or task inventory
                // may have raced group exit. Recheck only this pinned group.
                match recheck(
                    first.clone(),
                    &["stat", "inventory"],
                    &retried,
                    || self.fd.ready(),
                    || observe(&mut missed),
                )? {
                    Some(report) => Ok(report),
                    None => {
                        let state = self.exit_state().ok().flatten().ok_or(first)?;
                        let gap = early.is_none();
                        return Ok((state, early, gap));
                    }
                }
            }
            other => other,
        };
        let gap = missed.is_some();
        match (observed, missed) {
            (Ok((state, seen)), _) => {
                let gap = gap || seen.is_none();
                Ok((state, seen, gap))
            }
            (Err(e), Some(mut first)) => {
                if e.vanished()
                    && !e.secondary_close
                    && matches!(e.op, "inventory" | "stat")
                    && let Ok(Some(state)) = self.exit_state()
                {
                    return Ok((state, None, true));
                }
                // A sibling with a required unreadable attribute remains a
                // refusal of its own. Retain the first gap on failed cleanup.
                if e.op == "close" || e.secondary_close {
                    first.secondary_close = true;
                    return Err(first);
                }
                Err(if e.op == "inventory" && e.errno == EIO {
                    first
                } else {
                    e
                })
            }
            (Err(e), None) => Err(e),
        }
    }

    fn inspect_live(
        &self,
        mut row: Row,
        early: Option<Seen>,
        mut read: impl FnMut(&Dir, Row, Option<&PidFd>) -> Result<Option<Seen>>,
    ) -> Result<(State, Option<Seen>)> {
        // A live stat row can outlast the bound group. Avoid opening a
        // marker or argv for a confirmed exit. No marker is inferred and
        // an attempted read still owns its error. Check zombie siblings below.
        if (!row.zombie() || early.is_some())
            && let Some(state) = self.exit_state()?
        {
            return Ok((state, early));
        }
        if !row.zombie() {
            if let Some(seen) = read(&self.dir, row, None)? {
                return Ok((
                    if row.exiting() {
                        State::Exiting(row)
                    } else {
                        State::Live(row)
                    },
                    Some(seen),
                ));
            }
            if let Some(state) = self.exit_state()? {
                return Ok((state, None));
            }
            row = self.row()?;
        }
        let tasks = self.dir.dir(c"task", "inventory")?;
        let inspect = (|| {
            for tid in tasks.ids()? {
                if tid == row.pid {
                    continue;
                }
                let task = match tasks.id(tid, "thread_open") {
                    Err(e) if e.vanished() => continue,
                    other => other?,
                };
                let result = (|| {
                    let thread = task.row()?;
                    if thread.pid != tid {
                        return Err(Fault::new("identity", EIO));
                    }
                    if thread.zombie() {
                        return Ok(None);
                    }
                    let fd = PidFd::bind(tid, true)?;
                    let result = (|| {
                        task.thread_membership(row.pid, tid)?;
                        let current = task.row()?;
                        if (current.pid, current.start) != (tid, thread.start) {
                            return Err(Fault::new("identity", EIO));
                        }
                        if fd.ready()? {
                            return Ok(None);
                        }
                        read(&task, current, Some(&fd))
                    })();
                    checked(result, fd.close())
                })();
                match checked(result, task.close()) {
                    Ok(Some(seen)) => return Ok(Some(seen)),
                    Ok(None) => continue,
                    Err(e)
                        if e.vanished()
                            && !e.secondary_close
                            && matches!(e.op, "stat" | "status" | "pidfd_open") =>
                    {
                        continue;
                    }
                    Err(e) => return Err(e),
                }
            }
            Ok(None)
        })();
        let seen = checked(inspect, tasks.close())?;
        if let Some(seen) = seen {
            Ok((State::LeaderZombie(row), Some(seen)))
        } else if let Some(state) = self.exit_state()? {
            Ok((state, None))
        } else {
            Err(Fault::new("inventory", EIO))
        }
    }
}

// Give each newly attributed cgroup generation a first privacy observation
// before revisiting known groups. Keep PID order within both partitions and
// leave the ancestry-only observer's order unchanged.
fn sampling_order<'a>(
    groups: &'a BTreeMap<u32, Group>,
    known: &'a BTreeSet<Identity>,
    leaf: bool,
) -> impl Iterator<Item = &'a Group> {
    let fresh = move |group: &&Group| leaf && !known.contains(&group.key);
    groups
        .values()
        .filter(fresh)
        .chain(groups.values().filter(move |g| !fresh(g)))
}

#[derive(Default)]
pub struct Session {
    marker: Vec<u8>,
    pub leaf: Option<String>,
    allow_external: bool,
    groups: BTreeMap<u32, Group>,
    known: BTreeSet<Identity>,
    externals: BTreeSet<Identity>,
    leaks: BTreeSet<Identity>,
    argv_exit_gaps: u64,
    failure: Option<Fault>,
}
fn pairs(entries: &BTreeSet<Identity>) -> String {
    entries
        .iter()
        .map(|(p, s)| format!("[{p},{s}]"))
        .collect::<Vec<_>>()
        .join(",")
}
pub fn rows_json(rows: &Census) -> String {
    rows.iter()
        .map(|(p, r)| format!("\"{p}\":{}", r.json()))
        .collect::<Vec<_>>()
        .join(",")
}
impl Session {
    pub fn new(marker: Vec<u8>, allow_external: bool) -> Self {
        Self {
            marker,
            allow_external,
            ..Default::default()
        }
    }
    /// External consumers do not prevent initial leaf selection.
    pub(super) fn has_scoped_known(&self) -> bool {
        self.known.difference(&self.externals).next().is_some()
    }
    pub fn cmdline_failure_json(&self) -> String {
        let Some(fault) = self.failure.as_ref() else {
            return "null".into();
        };
        let Some(read) = fault.cmdline.as_ref() else {
            return "null".into();
        };
        let task = if fault.pid == fault.tid {
            "leader"
        } else {
            "thread"
        };
        let state = match read.pidfd {
            Some(PidEvent::Running) => "running",
            Some(PidEvent::Exited) => "exited",
            Some(PidEvent::HungUp) => "hung_up",
            None => "unavailable",
        };
        // A legacy record can lack the authenticated row sampled before the read.
        let sampled = read
            .sampled
            .map_or_else(String::new, |(task_state, exiting)| {
                format!(
                    ",\"sampled_state\":\"{}\",\"sampled_exiting\":{exiting}",
                    char::from(task_state)
                )
            });
        format!(
            "{{\"attempt\":{},\"prefix_bytes\":{},\"task\":\"{task}\",\"pidfd\":\"{state}\"{sampled}}}",
            read.attempt, read.prefix_bytes
        )
    }
    pub fn url_findings_json(&self) -> String {
        format!("[{}]", pairs(&self.leaks))
    }
    pub fn known_json(&self) -> String {
        let scoped = self.known.difference(&self.externals).copied().collect();
        format!("[{}]", pairs(&scoped))
    }
    pub fn close(mut self) -> Result<()> {
        let mut result = Ok(());
        for (_, g) in std::mem::take(&mut self.groups) {
            result = checked(result, g.close());
        }
        result
    }
    pub fn register(&mut self, root: &Dir, pid: u32, start: u64, admission: &str) -> Result<bool> {
        let row = match stat(root, pid, None) {
            Err(e) if e.vanished() => return Ok(false),
            r => r?,
        };
        if row.start != start || pid == 1 || pid == std::process::id() {
            return Ok(false);
        }
        let group = Group::bind(root, row, "registered")?;
        self.register_bound(root, group, admission, Group::close)
    }
    fn register_bound(
        &mut self,
        root: &Dir,
        mut g: Group,
        admission: &str,
        release: impl FnOnce(Group) -> Result<()>,
    ) -> Result<bool> {
        let authorized = self.registration_allowed(root, &mut g, admission);
        let Some(g) = retain_bound_group(g, authorized, release)? else {
            return Ok(false);
        };
        if g.external {
            self.externals.insert(g.key);
        }
        self.known.insert(g.key);
        if let Some(old) = self.groups.insert(g.key.0, g) {
            old.close()?;
        }
        Ok(true)
    }
    fn registration_allowed(&self, root: &Dir, g: &mut Group, admission: &str) -> Result<bool> {
        let (pid, start) = g.key;
        let allowed = if admission == "CHILD" {
            let owner = stat(root, std::process::id(), None)?.parent;
            g.row()?.parent == owner
                && (match &self.leaf {
                    Some(label) => members(label)?.contains(&pid),
                    None => true,
                })
        } else if admission == "ROOT" {
            // Walk from our real parent with pinned parent rows. A changed
            // edge confers no authority even when its numerical PID recurs.
            let mut child = stat(root, std::process::id(), None)?;
            let mut yes = false;
            while child.parent > 1 {
                let p = stat(root, child.parent, None)?;
                let c = stat(root, child.pid, None)?;
                if (c.parent, c.start) != (p.pid, child.start) || p.start > child.start {
                    break;
                }
                if (p.pid, p.start) == g.key {
                    yes = true;
                    break;
                }
                child = p;
            }
            yes && !g.fd.ready()?
        } else {
            let m = g
                .inspect_marker(&self.marker)
                .map_err(|e| {
                    let source = if self.known.contains(&g.key) {
                        "known_identity"
                    } else {
                        "registered"
                    };
                    e.at(pid, pid, start).in_scope("attribution", source)
                })?
                .1;
            g.external = self.allow_external && m.as_ref().is_some_and(|m| m.external);
            m.is_some_and(|m| m.found)
        };
        Ok(allowed)
    }
    fn auth_parent(&self, g: &Group, row: Row) -> Result<bool> {
        let Some(parent) = self.groups.get(&row.parent) else {
            return Ok(false);
        };
        if parent.fd.ready()? || parent.key.1 > row.start {
            return Ok(false);
        }
        let current = g.row()?;
        Ok(current.parent == row.parent && !parent.fd.ready()?)
    }
    pub fn sample(&mut self, root: &Dir) -> Result<String> {
        self.sample_for_engine(root, None)
    }
    pub fn sample_for_engine(
        &mut self,
        root: &Dir,
        engine: Option<EngineQuery<'_>>,
    ) -> Result<String> {
        if let Some(e) = &self.failure {
            return Err(e.clone());
        }
        let result = self.collect(root, engine, members);
        if let Err(e) = &result {
            self.failure = Some(e.clone());
        }
        result
    }
    fn collect(
        &mut self,
        root: &Dir,
        engine: Option<EngineQuery<'_>>,
        mut census: impl FnMut(&str) -> Result<BTreeSet<u32>>,
    ) -> Result<String> {
        let context = |mut e: Fault, pid, start, source, phase| {
            if e.pid == 0 {
                e = e.at(pid, pid, start);
            }
            e.in_scope(phase, source)
        };
        let mut reports = BTreeMap::new();
        let observe = |g: &Group| {
            g.sample_arguments(engine, self.leaf.as_deref(), || g.row())
                .map_err(|e| context(e, g.key.0, g.key.1, g.source, "sample"))
        };
        let mut admission_error = None;
        // A pinned group stays in scope after reparenting. Only the kernel or
        // a private fixture barrier supplies additional candidate identities.
        if let Some(label) = &self.leaf {
            for pid in census(label).map_err(|mut read| {
                read.membership = Some(MembershipRead::from_fault("enumerate", &read, None));
                read
            })? {
                if self.groups.contains_key(&pid) {
                    continue;
                }
                let candidate = Group::leaf_member(root, pid, Dir::registered_row);
                let start = candidate.as_ref().map_or(0, |g| g.key.1);
                match confirm_leaf_member(
                    candidate,
                    || Ok(census(label)?.contains(&pid)),
                    Group::close,
                ) {
                    Ok(Some(group)) => {
                        // The next admission may outlive this child. Observe
                        // only after confirmation, once in this pass.
                        reports.insert(pid, observe(&group));
                        self.groups.insert(pid, group);
                    }
                    Ok(None) => (),
                    Err(e) => {
                        admission_error = Some(context(e, pid, start, "registered", "attribution"));
                        break;
                    }
                }
            }
        } else {
            let mut pending: Vec<u32> = self.groups.keys().copied().collect();
            let mut index = 0;
            while index < pending.len() {
                let pid = pending[index];
                index += 1;
                let parent = &self.groups[&pid];
                if parent.fd.ready()? {
                    continue;
                }
                let external = parent.external;
                let Some(candidates) =
                    descendant_inventory(parent.children(), || parent.fd.ready())
                        .map_err(|e| context(e, pid, parent.key.1, parent.source, "attribution"))?
                else {
                    continue;
                };
                for child in candidates {
                    if child == std::process::id() || self.groups.contains_key(&child) {
                        continue;
                    }
                    let bind: Result<Option<Group>> = (|| {
                        let row = stat(root, child, None)?;
                        if row.parent != pid {
                            return Ok(None);
                        }
                        let mut group = Group::bind(root, row, "descendant")?;
                        let authorized = self.auth_parent(&group, row);
                        group.external = external;
                        retain_bound_group(group, authorized, Group::close)
                    })();
                    match bind {
                        Ok(Some(group)) => {
                            self.groups.insert(child, group);
                            pending.push(child);
                        }
                        Ok(None) => (),
                        Err(e) if e.vanished() && !e.secondary_close => (),
                        Err(e) => return Err(context(e, child, 0, "descendant", "attribution")),
                    }
                }
            }
        }
        if admission_error.is_none() {
            for g in sampling_order(&self.groups, &self.known, self.leaf.is_some()) {
                if !g.external {
                    reports.entry(g.key.0).or_insert_with(|| observe(g));
                }
            }
        }
        for (&pid, g) in &self.groups {
            if let Some(report) = reports.get(&pid) {
                if g.url_observed.get() {
                    self.leaks.insert(g.key);
                }
                if let Ok((_, _, gap)) = report {
                    self.argv_exit_gaps += u64::from(*gap);
                }
            }
            if g.external {
                self.externals.insert(g.key);
            } else if !self.allow_external || reports.get(&pid).is_some_and(Result::is_ok) {
                self.known.insert(g.key);
            }
        }
        // A failed admission stops discovery. Any earlier observation
        // failure remains primary, irrespective of numeric PID order.
        let first = reports
            .iter()
            .filter(|(pid, _)| !self.groups[pid].external)
            .filter_map(|(_, r)| r.as_ref().err())
            .min_by_key(|e| e.sequence);
        if let Some(first) = first {
            let mut first = first.clone();
            if let Some(later) = admission_error {
                first.secondary_close |= later.secondary_close || later.op == "close";
            }
            return Err(first);
        }
        if let Some(error) = admission_error {
            return Err(error);
        }
        let mut live = Census::new();
        let mut zombies = Vec::new();
        let mut gone = Vec::new();
        let mut engines = Vec::new();
        for (&pid, g) in &mut self.groups {
            if g.external {
                self.externals.insert(g.key);
                if g.fd.ready()? {
                    gone.push(pid);
                }
                continue;
            }
            let Some(report) = reports.remove(&pid) else {
                continue;
            };
            let (state, seen, _) = report?;
            // An admitted group may have exited during a later binding.
            // Keep any exposure, but never project a confirmed exit as a
            // live consumer or a candidate engine.
            let state = match state {
                State::Live(_) | State::Exiting(_) | State::LeaderZombie(_)
                    if self.leaf.is_some() =>
                {
                    g.exit_state()
                        .map_err(|e| context(e, pid, g.key.1, g.source, "sample"))?
                        .unwrap_or(state)
                }
                _ => state,
            };
            if let State::Live(row) | State::Exiting(row) = state
                && row.session == pid
                && row.group == pid
                && let Some(same) = seen.and_then(|s| s.result_match)
            {
                engines.push(format!("[{pid},{},{same}]", g.key.1));
            }
            match state {
                State::Live(row) | State::Exiting(row) | State::LeaderZombie(row) => {
                    live.insert(pid, row);
                }
                State::Terminated => zombies.push(pid),
                State::Gone => gone.push(pid),
            }
            g.source = "known_identity";
        }
        for pid in gone {
            self.groups.remove(&pid).unwrap().close()?;
        }
        let coverage = if self.leaf.is_some() {
            format!(",\"argv_exit_gaps\":{}", self.argv_exit_gaps)
        } else {
            String::new()
        };
        let candidates = engine.map_or_else(String::new, |_| {
            format!(",\"result_candidates\":[{}]", engines.join(","))
        });
        let now = crate::linux::monotonic()?;
        Ok(format!(
            "{{\"monotonic_ns\":{now},\"live\":{{{}}},\"zombies\":{zombies:?},\"url_in_argv\":[{}],\"known\":[{}],\"external\":[{}]{coverage}{candidates}}}",
            rows_json(&live),
            pairs(&self.leaks),
            pairs(&self.known),
            pairs(&self.externals)
        ))
    }
}
pub fn token(root: &Dir, pid: u32, marker: &[u8]) -> Result<bool> {
    let get = || -> Result<bool> {
        let row = stat(root, pid, None)?;
        let g = Group::bind(root, row, "registered")?;
        let report = g.inspect_marker(marker);
        let ok = checked(report, g.close())?;
        Ok(matches!(
            ok.0,
            State::Live(_) | State::LeaderZombie(_) | State::Exiting(_)
        ) && ok.1.is_some_and(|m| m.found))
    };
    match get() {
        Err(e)
            if matches!(e.op, "group_open" | "stat" | "pidfd_open" | "identity")
                && e.vanished() =>
        {
            Ok(false)
        }
        r => r,
    }
}
pub fn quiescent(root: &Dir, pid: u32, start: u64) -> Result<bool> {
    quiescent_with(root, pid, start, || {})
}

pub(super) fn quiescent_with(
    root: &Dir,
    pid: u32,
    start: u64,
    before_read: impl Fn(),
) -> Result<bool> {
    let read = |dir: &Dir, stage| {
        before_read();
        dir.quiescent_row(pid, stage)
    };
    quiescent_after_stat(
        start,
        read_stat(root, pid, None, |dir| read(dir, GroupStatRead::Initial)),
        |row| {
            let dir = root.id(row.pid, "group_open")?;
            Group::from_dir(dir, row, "registered", read, Group::release_fds)
        },
        || stat(root, pid, None),
    )
}

fn quiescent_after_stat(
    start: u64,
    row: Result<Row>,
    bind: impl FnOnce(Row) -> Result<Group>,
    read_again: impl FnOnce() -> Result<Row>,
) -> Result<bool> {
    let row = match row {
        Err(e) if e.vanished() => return Ok(true),
        r => r?,
    };
    if row.start != start {
        return Ok(true);
    }
    match bind(row) {
        Ok(g) => checked(g.fd.ready(), g.close()),
        Err(first) => confirm_disappearance(first, || read_again().map(|_| ())).map(|()| true),
    }
}

// Mounted by the native launcher from one delegated application leaf. The
// qualification namespace exposes no other cgroup membership control.
fn members(label: &str) -> Result<BTreeSet<u32>> {
    let mut file = std::fs::File::open(format!("/qualification/trials/{label}/members"))
        .map_err(|e| Fault::io("members_open", e))?;
    let mut bytes = Vec::new();
    let read =
        std::io::Read::read_to_end(&mut file, &mut bytes).map_err(|e| Fault::io("members_read", e));
    let result = read.and_then(|_| parse_members(&bytes));
    checked(result, crate::linux::finish(file.into()))
}

fn parse_members(bytes: &[u8]) -> Result<BTreeSet<u32>> {
    std::str::from_utf8(bytes)
        .map_err(|_| Fault::new("members_utf8", EIO))?
        .split_terminator('\n')
        .map(|word| {
            if word.is_empty() || !word.bytes().all(|b| b.is_ascii_digit()) {
                return Err(Fault::new("members_integer", EIO));
            }
            let pid = word
                .parse::<u32>()
                .map_err(|_| Fault::new("members_integer", EIO))?;
            if pid == 0 {
                Err(Fault::new("members_zero", EIO))
            } else {
                Ok(pid)
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::linux::{ENOENT, ESRCH};
    use std::io::{self, Read, Write};
    use std::os::fd::OwnedFd;
    use std::os::unix::net::UnixStream;
    use std::process::{Child, Command, Stdio};
    use std::time::Duration;

    #[test]
    fn descendant_inventory_repolls_only_clean_disappearances_and_keeps_the_first_fault() {
        for children in [BTreeSet::new(), BTreeSet::from([17, 29])] {
            let result = descendant_inventory(Ok(children.clone()), || panic!("unexpected repoll"));
            assert_eq!(result, Ok(Some(children)));
        }
        let hard = Fault::new("inventory", EIO);
        let close = Fault::new("close", ENOENT);
        let missing = Fault::new("inventory", ENOENT);
        let failed_release = checked::<()>(Err(missing), Err(close.clone())).unwrap_err();
        for first in [hard, close, failed_release] {
            let result = descendant_inventory(Err(first.clone()), || panic!("unexpected repoll"));
            assert_eq!(result, Err(first));
        }
        for errno in [ENOENT, ESRCH] {
            for poll in [Some(true), Some(false), None] {
                let first = Fault::new("inventory", errno);
                let mut expected = first.clone();
                let calls = Cell::new(0);
                let result = descendant_inventory(Err(first), || {
                    calls.set(calls.get() + 1);
                    poll.ok_or_else(|| Fault::new("poll", EIO))
                });
                assert_eq!(calls.get(), 1);
                match poll {
                    Some(true) => assert_eq!(result, Ok(None)),
                    Some(false) => assert_eq!(result, Err(expected)),
                    None => {
                        expected.descendant_repoll_errno = Some(EIO);
                        assert_eq!(result, Err(expected));
                        let reply = crate::reply(&Err(result.unwrap_err()));
                        crate::tests::assert_error_detail(
                            &reply,
                            "inventory",
                            errno,
                            Some(("descendant_repoll_errno", EIO)),
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn last_exit_check_keeps_the_first_fault_and_failed_cleanup() {
        let first = Fault::new("cmdline_open", ENOENT);
        let operations = ["cmdline_open", "stat"];
        for second in [
            Err(Fault::new("close", EIO)),
            checked::<bool>(
                Err(Fault::new("stat", ESRCH)),
                Err(Fault::new("close", EIO)),
            ),
        ] {
            let calls = Cell::new(0);
            let retried = Cell::new(false);
            let error = recheck(
                first.clone(),
                &operations,
                &retried,
                || {
                    calls.set(calls.get() + 1);
                    if calls.get() == 1 {
                        Ok(false)
                    } else {
                        second.clone()
                    }
                },
                || Err::<(), _>(Fault::new("stat", ESRCH)),
            )
            .unwrap_err();
            assert_eq!(calls.get(), 2);
            assert!(retried.get());
            assert_eq!(error.sequence, first.sequence);
            assert_eq!((error.op, error.errno), ("cmdline_open", ENOENT));
            assert!(error.secondary_close);
            assert!(!error.vanished());
        }
    }

    #[test]
    fn refused_group_binding_releases_only_acquired_owners_and_keeps_the_first_fault() {
        let root = Dir::root().unwrap();
        let pid = std::process::id();
        let row = stat(&root, pid, None).unwrap();
        for case in [
            "first-read",
            "first-identity",
            "bind",
            "last-read",
            "last-identity",
            "ok",
        ] {
            for close_fails in [false, true] {
                let dir = root.id(pid, "group_open").unwrap();
                let mut expected = row;
                let late = matches!(case, "last-read" | "last-identity" | "ok");
                if case == "bind" {
                    // pidfd_open(0) cannot select a process.
                    expected.pid = 0;
                }
                let reads = Cell::new(0);
                let released = Cell::new(None);
                let first_read = Fault::new("stat", ESRCH);
                let result = Group::from_dir(
                    dir,
                    expected,
                    "registered",
                    |dir, _| {
                        let step = reads.get() + 1;
                        reads.set(step);
                        let mut observed = dir.row()?;
                        match (case, step) {
                            ("first-read", 1) | ("last-read", 2) => return Err(first_read.clone()),
                            ("first-identity", 1) => {
                                observed.start = observed.start.wrapping_add(1)
                            }
                            ("last-identity", 2) => observed.pid ^= 1,
                            ("bind", 1) => observed.pid = 0,
                            _ => (),
                        }
                        Ok(observed)
                    },
                    |dir, fd| {
                        assert_eq!(released.replace(Some(fd.is_some())), None);
                        Group::release_fds(dir, fd).expect("close the owned fixture descriptors");
                        if close_fails {
                            Err(Fault::new("close", EIO))
                        } else {
                            Ok(())
                        }
                    },
                );
                assert_eq!(reads.get(), if late { 2 } else { 1 });
                if case == "ok" {
                    assert_eq!(released.get(), None);
                    result.unwrap().close().unwrap();
                    continue;
                }
                let first = result.err().expect("group admission should fail");
                assert_eq!(released.get(), Some(late));
                assert_eq!(first.secondary_close, close_fails);
                match case {
                    "first-read" | "last-read" => {
                        assert_eq!(
                            (first.op, first.errno, first.sequence),
                            ("stat", ESRCH, first_read.sequence)
                        );
                        assert_eq!(first.vanished(), !close_fails);
                    }
                    "bind" => assert_eq!(
                        (first.op, first.errno),
                        ("pidfd_open", crate::linux::EINVAL)
                    ),
                    _ => assert_eq!((first.op, first.errno), ("identity", EIO)),
                }
            }
        }
        root.close().unwrap();
    }

    #[test]
    fn snapshot_sentinel_requires_two_clean_pid_directory_absences() {
        let pid = 17;
        let sentinel = Fault::new("snapshot_group_sentinel", EIO);
        let absent = Fault::new("group_open", ENOENT);
        let close = Fault::new("close", ENOENT);
        for first in [
            Fault::new("snapshot_group_negative", EIO),
            Fault::new("registered_group_sentinel", EIO),
            Fault::new("snapshot_group_sentinel", crate::linux::EINVAL),
            checked::<Row>(Err(sentinel.clone()), Err(close.clone())).unwrap_err(),
        ] {
            let expected = first.clone().at(pid, pid, 0);
            let result = snapshot_row(pid, Err(first), || panic!("unexpected confirmation"));
            assert_eq!(result, Err(expected));
        }

        for step in [1, 2] {
            for (confirmation, secondary) in [
                (Ok(()), false),
                (Err(Fault::new("group_open", ESRCH)), false),
                (Err(Fault::new("group_open", EIO)), false),
                (Err(Fault::new("group_open", 13)), false), // EACCES
                (Err(Fault::new("stat", ENOENT)), false),
                (Err(close.clone()), true),
                (checked(Err(absent.clone()), Err(close.clone())), true),
            ] {
                let calls = Cell::new(0);
                let result = snapshot_row(pid, Err(sentinel.clone()), || {
                    calls.set(calls.get() + 1);
                    if calls.get() == step {
                        confirmation.clone()
                    } else {
                        Err(absent.clone())
                    }
                });
                let mut expected = sentinel.clone().at(pid, pid, 0);
                expected.secondary_close = secondary;
                assert_eq!(result, Err(expected));
                assert_eq!(calls.get(), step);
            }
        }

        let calls = Cell::new(0);
        let result = snapshot_row(pid, Err(sentinel), || {
            calls.set(calls.get() + 1);
            Err(absent.clone())
        });
        assert_eq!(calls.get(), 2);
        assert_eq!(result, Ok(None));
    }

    #[test]
    fn snapshot_refuses_a_close_error_while_confirming_absence() {
        let pid = 17;
        let first = Fault::new("stat", ESRCH);
        let flagged = checked::<Row>(Err(first.clone()), Err(Fault::new("close", EIO)));
        let error =
            snapshot_row(pid, flagged, || panic!("failed cleanup cannot be retried")).unwrap_err();
        assert_eq!(error.sequence, first.sequence);
        assert_eq!((error.op, error.errno, error.pid), ("stat", ESRCH, pid));
        assert!(error.secondary_close);

        for confirmation in [
            Err(Fault::new("close", EIO)),
            Err(Fault::new("close", ENOENT)),
            checked::<()>(
                Err(Fault::new("group_open", ENOENT)),
                Err(Fault::new("close", EIO)),
            ),
        ] {
            let first = Fault::new("stat", ESRCH);
            let error = snapshot_row(pid, Err(first.clone()), || confirmation.clone()).unwrap_err();
            assert_eq!(error.sequence, first.sequence);
            assert_eq!((error.op, error.errno, error.pid), ("stat", ESRCH, pid));
            assert!(error.secondary_close);
        }
        assert_eq!(
            snapshot_row(pid, Err(first), || Err(Fault::new("group_open", ENOENT))),
            Ok(None)
        );
    }

    #[test]
    fn quiescence_refuses_a_close_error_while_confirming_absence() {
        let row = Row {
            pid: 17,
            state: b'S',
            parent: 1,
            group: 17,
            session: 17,
            start: 42,
            flags: 0,
        };
        let first = Fault::new("stat", ENOENT);
        let flagged = checked::<Row>(Err(first.clone()), Err(Fault::new("close", EIO)));
        let error = quiescent_after_stat(
            row.start,
            flagged,
            |_| panic!("failed cleanup cannot bind"),
            || panic!("failed cleanup cannot be retried"),
        )
        .unwrap_err();
        assert_eq!(error.sequence, first.sequence);
        assert!(error.secondary_close);

        for second in [
            Err(Fault::new("close", EIO)),
            Err(Fault::new("close", ESRCH)),
            checked::<Row>(
                Err(Fault::new("stat", ESRCH)),
                Err(Fault::new("close", EIO)),
            ),
        ] {
            let first = Fault::new("pidfd_open", ENOENT);
            let error = quiescent_after_stat(row.start, Ok(row), |_| Err(first.clone()), || second)
                .unwrap_err();
            assert_eq!(error.sequence, first.sequence);
            assert_eq!((error.op, error.errno), ("pidfd_open", ENOENT));
            assert!(error.secondary_close);
        }
        assert_eq!(
            quiescent_after_stat(
                row.start,
                Ok(row),
                |_| Err(first),
                || Err(Fault::new("stat", ESRCH))
            ),
            Ok(true)
        );
    }

    #[test]
    fn incomplete_argument_reads_keep_the_refusal_and_only_confirmed_exposure() {
        use std::io::Cursor;
        struct End {
            calls: usize,
            fault: bool,
        }
        impl Read for End {
            fn read(&mut self, _block: &mut [u8]) -> io::Result<usize> {
                self.calls += 1;
                if self.fault {
                    Err(io::Error::from_raw_os_error(ESRCH))
                } else {
                    Ok(0)
                }
            }
        }
        for (prefix, fault, exposed, expected_attempt) in [
            (b"fixture\0--flag\0".as_slice(), false, false, 0),
            (b"".as_slice(), true, false, 1),
            (b"fixture\0--f".as_slice(), true, false, 2),
            (b"fixture\0httPs://".as_slice(), true, true, 2),
        ] {
            let positive = Cell::new(false);
            let mut tail = End { calls: 0, fault };
            let mut bytes = Vec::new();
            let result = crate::linux::read_arguments(
                &mut Cursor::new(prefix).chain(&mut tail),
                &mut bytes,
                MEMORY_MAX,
            );
            assert_eq!(tail.calls, 1, "required EOF or failure was never read");
            assert_eq!(bytes, prefix);
            let seen = observe_arguments(&bytes, result, &positive, None);
            assert_eq!(positive.get(), exposed);
            if fault {
                let first = seen.unwrap_err();
                assert_eq!((first.op, first.errno), ("cmdline_read", ESRCH));
                let detail = first.cmdline.unwrap();
                assert_eq!(
                    (detail.attempt, detail.prefix_bytes),
                    (expected_attempt, prefix.len())
                );
            } else {
                assert!(!seen.unwrap().found);
            }
        }
    }

    #[test]
    fn engine_projection_requires_complete_post_exec_arguments_and_preserves_positive_prefixes() {
        let query = EngineQuery {
            script: b"/scope/download-video.sh",
            admitted: Some(b"/private/result.txt"),
        };
        let cmd = b"bash\0/scope/download-video.sh\0--output-dir\0/out\0--machine-progress\0--result-file\0/private/result.txt\0--url-file\0/in\0--mode\0video\0";
        assert_eq!(engine_result(cmd, query).unwrap(), Some(true));
        assert_eq!(
            engine_result(
                cmd,
                EngineQuery {
                    admitted: None,
                    ..query
                }
            )
            .unwrap(),
            Some(false)
        );
        assert_eq!(
            engine_result(&[b"bash\0-c\0script\0".as_slice(), cmd].concat(), query).unwrap(),
            None
        );
        assert_eq!(
            engine_result(&cmd[..cmd.len() - 1], query).unwrap_err().op,
            "result_argv"
        );
        assert_eq!(
            engine_result(&[cmd.as_slice(), b"--result-file\0other\0"].concat(), query)
                .unwrap_err()
                .op,
            "result_argv"
        );
        let partial = [cmd.as_slice(), b"https://fixture.invalid"].concat();
        let positive = Cell::new(false);
        let first = Fault::new("cmdline_read", ESRCH);
        let refusal =
            observe_arguments(&partial, Err(first.clone()), &positive, Some(query)).unwrap_err();
        assert_eq!(refusal, first);
        assert!(positive.get());
    }

    #[test]
    fn cgroup_members_preserve_incomplete_observations() {
        assert!(parse_members(b"").unwrap().is_empty());
        assert_eq!(
            parse_members(b"7\n81\n7\n").unwrap(),
            BTreeSet::from([7, 81])
        );
        for (bytes, operation) in [
            (b"9\n0\n".as_slice(), "members_zero"),
            (b"9\n\xff", "members_utf8"),
            (b"9\nx\n", "members_integer"),
            (b" \n", "members_integer"),
            (b"\n", "members_integer"),
            (b"+9\n", "members_integer"),
            (b"9\n4294967296", "members_integer"),
        ] {
            let fault = parse_members(bytes).unwrap_err();
            assert_eq!((fault.op, fault.errno), (operation, EIO));
        }
    }

    #[test]
    fn leaf_binding_refusal_keeps_the_first_fault_and_recheck_cause() {
        let first = Fault::new("group_open", ENOENT);
        let samples = Cell::new(0);
        let refusal = confirm_leaf_member::<()>(
            Err(first.clone()),
            || {
                samples.set(samples.get() + 1);
                checked(
                    Err(Fault::new("members_zero", EIO)),
                    Err(Fault::new("close", EIO)),
                )
            },
            |_| panic!("failed binding acquired no group"),
        )
        .unwrap_err();
        assert_eq!(samples.get(), 1);
        assert_eq!(
            (refusal.sequence, refusal.op, refusal.errno),
            (first.sequence, "group_open", ENOENT)
        );
        assert!(refusal.secondary_close);
        let detail = refusal.membership.as_ref().unwrap();
        assert_eq!(
            (detail.stage, detail.operation, detail.errno),
            ("confirm-missing", "members_zero", EIO)
        );
        assert!(detail.read_close_failed);
        assert_eq!(detail.release_errno, None);
        assert!(!detail.both_releases_failed);

        for present in [false, true] {
            let samples = Cell::new(0);
            let outcome = confirm_leaf_member::<()>(
                Err(first.clone()),
                || {
                    samples.set(samples.get() + 1);
                    Ok(present)
                },
                |_| panic!("failed binding acquired no group"),
            );
            assert_eq!(samples.get(), 1);
            assert_eq!(
                outcome,
                if present {
                    Err(first.clone())
                } else {
                    Ok(None)
                }
            );
        }
        let nontransient = Fault::new("identity", EIO);
        let outcome = confirm_leaf_member::<()>(
            Err(nontransient.clone()),
            || panic!("a hard binding refusal must end the sample"),
            |_| panic!("failed binding acquired no group"),
        );
        assert_eq!(outcome, Err(nontransient));
    }

    #[test]
    fn leaf_binding_release_and_transfer_follow_the_second_census() {
        for present in [false, true] {
            let released = Cell::new(None);
            let outcome = confirm_leaf_member(
                Ok(71),
                || Ok(present),
                |group| {
                    released.set(Some(group));
                    Ok(())
                },
            )
            .unwrap();
            assert_eq!(outcome, present.then_some(71));
            assert_eq!(released.get(), (!present).then_some(71));
        }
        let read = Fault::new("members_zero", EIO);
        for failures in 0..=2 {
            let released = Cell::new(0);
            let result = confirm_leaf_member(
                Ok(71),
                || Err(read.clone()),
                |group| {
                    assert_eq!(group, 71);
                    released.set(released.get() + 1);
                    match failures {
                        0 => Ok(()),
                        1 => Err(Fault::new("close", crate::linux::EINVAL)),
                        _ => checked(
                            Err(Fault::new("close", crate::linux::EINVAL)),
                            Err(Fault::new("close", EIO)),
                        ),
                    }
                },
            )
            .unwrap_err();
            assert_eq!(released.get(), 1);
            assert_eq!(
                (result.sequence, result.op, result.errno),
                (read.sequence, "members_zero", EIO)
            );
            assert_eq!(result.secondary_close, failures > 0);
            let detail = result.membership.as_ref().unwrap();
            assert_eq!(
                (detail.stage, detail.operation, detail.errno),
                ("confirm-bound", "members_zero", EIO)
            );
            assert!(!detail.read_close_failed);
            assert_eq!(
                detail.release_errno,
                (failures > 0).then_some(crate::linux::EINVAL)
            );
            assert_eq!(detail.both_releases_failed, failures == 2);
        }
    }

    #[test]
    fn descendant_authentication_collects_release_status() {
        for authorized in [Ok(true), Ok(false), Err(Fault::new("stat", ENOENT))] {
            for fail_close in [false, true] {
                let releases = Cell::new(0);
                let close_fault = Fault::new("close", EIO);
                let result = retain_bound_group(17, authorized.clone(), |candidate| {
                    assert_eq!(candidate, 17);
                    releases.set(releases.get() + 1);
                    if fail_close {
                        Err(close_fault.clone())
                    } else {
                        Ok(())
                    }
                });
                match authorized.as_ref() {
                    Ok(true) => {
                        assert_eq!(result.unwrap(), Some(17));
                        assert_eq!(releases.get(), 0);
                    }
                    Ok(false) if !fail_close => assert_eq!(result.unwrap(), None),
                    Ok(false) => assert_eq!(result.unwrap_err(), close_fault),
                    Err(first) => {
                        let found = result.unwrap_err();
                        assert_eq!(found.sequence, first.sequence);
                        assert_eq!((found.op, found.errno), (first.op, first.errno));
                        assert_eq!(found.secondary_close, fail_close);
                        assert_eq!(found.vanished(), !fail_close);
                    }
                }
                if !matches!(authorized, Ok(true)) {
                    assert_eq!(releases.get(), 1);
                }
            }
        }
    }

    #[test]
    fn registration_releases_a_group_after_child_recheck_fails() {
        for fail_close in [false, true] {
            let (root, group, child) = fixture();
            let key = group.key;
            drop(child);
            assert_eq!(group.fd.event().unwrap(), PidEvent::HungUp);

            let mut session = Session::new(b"PRIVATE_REG_TEST=owned".to_vec(), false);
            let mut releases = 0;
            let error = session
                .register_bound(&root, group, "CHILD", |candidate| {
                    releases += 1;
                    assert_eq!(candidate.key, key);
                    candidate.close().unwrap();
                    if fail_close {
                        Err(Fault::new("close", EIO))
                    } else {
                        Ok(())
                    }
                })
                .unwrap_err();
            assert_eq!(releases, 1);
            assert_eq!(error.op, "stat");
            assert!(matches!(error.errno, ENOENT | ESRCH));
            assert_eq!(error.secondary_close, fail_close);
            assert!(session.groups.is_empty() && session.known.is_empty());
            session.close().unwrap();
            root.close().unwrap();
        }
    }

    struct FixtureChild {
        process: Child,
    }

    impl Drop for FixtureChild {
        fn drop(&mut self) {
            // Only a waitable child that is still running may receive a signal.
            // On a wait error, release the private input gate and preserve the error.
            let first = match self.process.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => self.process.kill(),
                Err(error) => Err(error),
            };
            drop(self.process.stdin.take());
            let reaped = self.process.wait();
            if let Err(error) = first.and(reaped.map(|_| ())) {
                if std::thread::panicking() {
                    let _ = writeln!(io::stderr().lock(), "fixture child cleanup failed: {error}");
                } else {
                    panic!("fixture child cleanup failed: {error}");
                }
            }
        }
    }

    fn fixture() -> (Dir, Group, FixtureChild) {
        held_fixture(
            Command::new("/usr/bin/sh").args([
                "-c",
                "printf R || exit 1; read -r gate; exit 37",
                "https://fixture.invalid/",
            ]),
            b"",
        )
    }

    fn held_fixture(command: &mut Command, bootstrap: &[u8]) -> (Dir, Group, FixtureChild) {
        let (mut ready, announce) = UnixStream::pair().unwrap();
        ready
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        let process = command
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(OwnedFd::from(announce))
            .spawn()
            .unwrap();
        let mut child = FixtureChild { process };
        child
            .process
            .stdin
            .as_mut()
            .unwrap()
            .write_all(bootstrap)
            .unwrap();
        // Sample argv only after the shell has entered its script. Stdin keeps
        // that generation alive until the test explicitly releases it.
        let mut ack = [0];
        let received = ready.read_exact(&mut ack);
        if received.is_err() || ack != *b"R" {
            panic!("fixture startup acknowledgement failed: {received:?}, {ack:?}");
        }
        let root = Dir::root().unwrap();
        let row = stat(&root, child.process.id(), None).unwrap();
        let group = Group::bind(&root, row, "registered").unwrap();
        (root, group, child)
    }

    #[test]
    fn fixture_reaps_its_owned_child_when_an_assertion_unwinds() {
        let mut pinned = None;
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let (_root, _group, child) = fixture();
            pinned = Some(PidFd::bind(child.process.id(), false).unwrap());
            std::panic::panic_any(19_u32);
        }));
        assert_eq!(result.unwrap_err().downcast_ref::<u32>(), Some(&19));
        let pinned = pinned.unwrap();
        assert_eq!(pinned.event().unwrap(), PidEvent::HungUp);
        pinned.close().unwrap();
    }

    #[test]
    fn cgroup_argv_is_read_before_the_leader_can_disappear_during_stat() {
        let engine = EngineQuery {
            script: b"/dev/stdin",
            admitted: Some(b"result.txt"),
        };
        for stat_received in [true, false] {
            let (root, group, mut child) = held_fixture(
                Command::new("/usr/bin/bash").args([
                    "/dev/stdin",
                    "--output-dir",
                    "https://fixture.invalid/",
                    "--machine-progress",
                    "--result-file",
                    "result.txt",
                    "--url-file",
                    "url.txt",
                ]),
                b"trap 'exit 37' EXIT\nprintf R || exit 1\n",
            );
            // An independent read must match. Do not prime the group's URL latch.
            let positive = Cell::new(false);
            let actual = Field::Arguments(&positive, Some(engine))
                .read(&group.dir)
                .unwrap();
            assert!(positive.get() && !group.url_observed.get());
            assert_eq!(actual.result_match, Some(true));

            let mut session = Some(Session::default());
            assert_eq!(
                crate::command(&["LEAF", "test"], &root, &mut session).unwrap(),
                "true"
            );
            let mut released = false;
            let (state, seen, gap) = group
                .sample_arguments(
                    Some(engine),
                    session.as_ref().unwrap().leaf.as_deref(),
                    || {
                        let row = group.row()?;
                        assert!(!released && !row.zombie());
                        drop(child.process.stdin.take());
                        assert_eq!(child.process.wait().unwrap().code(), Some(37));
                        released = true;
                        if stat_received { Ok(row) } else { group.row() }
                    },
                )
                .unwrap();
            assert!(released && matches!(state, State::Gone));
            assert!(group.url_observed.get(), "missed live fixture URL");
            assert!(!gap && seen.is_some_and(|s| s.found && s.result_match.is_none()));
            group.close().unwrap();
            root.close().unwrap();
        }
    }

    #[test]
    fn early_argv_does_not_replace_a_live_read_or_hide_its_error() {
        let (root, group, mut child) = fixture();
        let first = Fault::new("cmdline_read", ESRCH);
        let mut attempted = false;
        let error = group
            .inspect_with_leader_row(
                None,
                || group.row(),
                LeaderProbe::CgroupArguments,
                |_| {
                    assert!(group.url_observed.get() && !attempted);
                    attempted = true;
                    Err(first.clone())
                },
            )
            .err()
            .unwrap();
        assert!(attempted && group.url_observed.get());
        assert_eq!(
            (error.op, error.errno, error.sequence),
            ("cmdline_read", ESRCH, first.sequence)
        );
        drop(child.process.stdin.take());
        assert_eq!(child.process.wait().unwrap().code(), Some(37));
        group.close().unwrap();
        root.close().unwrap();
    }

    #[test]
    fn early_argv_requires_nonempty_eof_and_preserves_partial_exposure() {
        let (root, group, mut child) = fixture();
        let retried = Cell::new(false);
        let mut missed = None;
        let empty = group
            .early_arguments(&retried, &mut missed, || {
                observe_arguments(b"", Ok(()), &group.url_observed, None)
            })
            .unwrap();
        assert!(empty.is_none() && !group.url_observed.get());
        let first = Fault::new("cmdline_read", ESRCH);
        let error = group
            .early_arguments(&retried, &mut missed, || {
                observe_arguments(b"https://", Err(first.clone()), &group.url_observed, None)
            })
            .unwrap_err();
        assert_eq!(
            (error.sequence, error.pid, error.start),
            (first.sequence, group.key.0, group.key.1)
        );
        assert!(group.url_observed.get() && missed.is_none() && !retried.get());
        drop(child.process.stdin.take());
        assert_eq!(child.process.wait().unwrap().code(), Some(37));
        group.close().unwrap();
        root.close().unwrap();
    }

    #[test]
    fn short_lived_new_member_is_not_queued_behind_a_known_group() {
        let (root_a, group_a, child_a) = fixture();
        let (root_b, group_b, child_b) = fixture();
        // Always put the older observation first in numeric order, even at PID wrap.
        let ((known, mut survivor), (fresh, mut short)) = if group_a.key < group_b.key {
            ((group_a, child_a), (group_b, child_b))
        } else {
            ((group_b, child_b), (group_a, child_a))
        };
        let old_key = known.key;
        let new_key = fresh.key;
        let mut session = Session::default();
        session.known.insert(old_key);
        session.known.insert((new_key.0, new_key.1 ^ 1));
        session.groups.insert(old_key.0, known);
        session.groups.insert(new_key.0, fresh);
        let ordinary = sampling_order(&session.groups, &session.known, false).map(|g| g.key);
        assert!(ordinary.eq([old_key, new_key]));
        let mut visited = Vec::new();
        for group in sampling_order(&session.groups, &session.known, true) {
            if group.key == old_key {
                drop(short.process.stdin.take());
                assert_eq!(short.process.wait().unwrap().code(), Some(37));
            }
            group
                .sample_arguments(None, Some("test"), || group.row())
                .unwrap();
            visited.push(group.key);
        }
        assert!(
            session.groups[&new_key.0].url_observed.get(),
            "missed new member URL"
        );
        assert_eq!(visited, [new_key, old_key]);
        assert!(session.groups[&old_key.0].url_observed.get());
        session.known.insert(new_key);
        let repeated = sampling_order(&session.groups, &session.known, true).map(|g| g.key);
        assert!(repeated.eq([old_key, new_key]));
        drop(survivor.process.stdin.take());
        assert_eq!(survivor.process.wait().unwrap().code(), Some(37));
        session.close().unwrap();
        root_a.close().unwrap();
        root_b.close().unwrap();
    }

    #[test]
    fn member_read_precedes_the_next_admission_or_its_refusal() {
        for (refuse, malformed) in [(false, false), (true, false), (true, true)] {
            let start = || {
                if !malformed {
                    return fixture();
                }
                held_fixture(
                    Command::new("/usr/bin/bash").args([
                        "/dev/stdin",
                        "--output-dir",
                        "https://fixture.invalid/",
                        "--machine-progress",
                        "--result-file",
                    ]),
                    b"trap 'exit 37' EXIT\nprintf R || exit 1\n",
                )
            };
            let (root_a, group_a, child_a) = start();
            let (root_b, group_b, child_b) = start();
            let ((first, mut short), (second, mut long)) = if group_a.key < group_b.key {
                ((group_a, child_a), (group_b, child_b))
            } else {
                ((group_b, child_b), (group_a, child_a))
            };
            let (one, two) = (first.key, second.key);
            first.close().unwrap();
            second.close().unwrap();
            let mut session = Session {
                leaf: Some("test".into()),
                ..Session::default()
            };
            let mut reads = 0;
            let engine = malformed.then_some(EngineQuery {
                script: b"/dev/stdin",
                admitted: None,
            });
            let result = session.collect(&root_a, engine, |label| {
                assert_eq!(label, "test");
                reads += 1;
                if reads == 3 {
                    // This is the second member's confirmation. The first
                    // child was alive through its entire admission.
                    drop(short.process.stdin.take());
                    assert_eq!(short.process.wait().unwrap().code(), Some(37));
                    if refuse {
                        return Err(Fault::new("members_zero", EIO));
                    }
                    return Ok(BTreeSet::from([two.0]));
                }
                Ok(BTreeSet::from([one.0, two.0]))
            });
            assert_eq!(reads, 3);
            assert!(session.leaks.contains(&one), "lost admitted member URL");
            assert_eq!(session.leaks.contains(&two), !refuse);
            assert_eq!(session.groups.contains_key(&two.0), !refuse);
            if malformed {
                let fault = result.unwrap_err();
                assert_eq!((fault.op, fault.errno), ("result_argv", EIO));
                assert_eq!(fault.pid, one.0);
            } else if refuse {
                let fault = result.unwrap_err();
                assert_eq!((fault.op, fault.errno), ("members_zero", EIO));
                assert_eq!(fault.membership.unwrap().stage, "confirm-bound");
            } else {
                let reply = result.unwrap();
                assert!(reply.contains(&format!("\"{}\":", two.0)));
                assert!(!reply.contains(&format!("\"{}\":", one.0)));
                assert!(!session.groups.contains_key(&one.0));
            }
            drop(long.process.stdin.take());
            assert_eq!(long.process.wait().unwrap().code(), Some(37));
            session.close().unwrap();
            root_a.close().unwrap();
            root_b.close().unwrap();
        }
    }

    #[test]
    fn terminal_after_leader_stat_is_an_unread_gap_before_attribute_open() {
        for (probe, end_before_open, reap_before_open, exiting_bit) in [
            (LeaderProbe::Arguments, true, false, false),
            (LeaderProbe::Arguments, true, true, false),
            (LeaderProbe::Arguments, false, false, false),
            (LeaderProbe::Arguments, false, false, true),
            (LeaderProbe::Marker, true, false, false),
            (LeaderProbe::Marker, true, true, false),
        ] {
            let (root, group, mut child) = fixture();
            let mut sampled = 0;
            let mut opens = 0;
            let (state, seen, gap) = group
                .inspect_with_leader_row(
                    None,
                    || {
                        let mut row = group.row()?;
                        assert_eq!((row.pid, row.start), group.key);
                        assert!(!row.zombie());
                        sampled += 1;
                        if end_before_open {
                            drop(child.process.stdin.take());
                            if reap_before_open {
                                assert_eq!(child.process.wait().unwrap().code(), Some(37));
                            } else {
                                let deadline = std::time::Instant::now() + Duration::from_secs(5);
                                while !group.fd.ready()? {
                                    assert!(
                                        std::time::Instant::now() < deadline,
                                        "owned child did not exit"
                                    );
                                    std::thread::yield_now();
                                }
                                assert!(matches!(group.exit_state()?, Some(State::Terminated)));
                            }
                        }
                        if exiting_bit {
                            row.flags |= 4;
                        }
                        Ok(row)
                    },
                    probe,
                    |dir| {
                        opens += 1;
                        if probe == LeaderProbe::Marker {
                            return Err(Fault::new("environ_open", 13));
                        }
                        Field::Arguments(&group.url_observed, None).read(dir)
                    },
                )
                .unwrap();
            assert_eq!(sampled, 1);
            assert_eq!(opens, usize::from(!end_before_open));
            assert_eq!(gap, end_before_open);
            if end_before_open {
                if reap_before_open {
                    assert!(matches!(state, State::Gone));
                } else {
                    assert!(matches!(state, State::Terminated));
                    assert_eq!(child.process.wait().unwrap().code(), Some(37));
                }
                assert!(seen.is_none() && !group.url_observed.get());
            } else {
                assert!(if exiting_bit {
                    matches!(state, State::Exiting(_))
                } else {
                    matches!(state, State::Live(_))
                });
                assert!(seen.unwrap().found && group.url_observed.get());
                drop(child.process.stdin.take());
                assert_eq!(child.process.wait().unwrap().code(), Some(37));
            }
            group.close().unwrap();
            root.close().unwrap();
        }
    }

    #[test]
    fn marker_refusal_after_a_live_poll_survives_group_exit() {
        for (operation, exiting) in [("environ_open", false), ("environ_read", true)] {
            let (root, group, mut child) = fixture();
            let first = Fault::new(operation, 13);
            let mut attempts = 0;
            let failure = group
                .inspect_with_leader_row(
                    None,
                    || {
                        let mut row = group.row()?;
                        if exiting {
                            row.flags |= 4;
                        }
                        Ok(row)
                    },
                    LeaderProbe::Marker,
                    |_| {
                        attempts += 1;
                        drop(child.process.stdin.take());
                        assert_eq!(child.process.wait().unwrap().code(), Some(37));
                        Err(first.clone())
                    },
                )
                .err()
                .unwrap();
            assert_eq!(attempts, 1);
            assert_eq!(
                (failure.sequence, failure.op, failure.errno),
                (first.sequence, operation, 13)
            );
            group.close().unwrap();
            root.close().unwrap();
        }
    }

    #[test]
    fn leaf_admission_and_known_reply_exclude_only_exact_external_identities() {
        let root = Dir::root().unwrap();
        let external = (17, 2);
        let local = (17, 3);
        for (known, expected, admit) in [
            (vec![], "[]", true),
            (vec![external], "[]", true),
            (vec![local], "[[17,3]]", false),
            (vec![external, local], "[[17,3]]", false),
        ] {
            let mut session = Some(Session {
                known: known.into_iter().collect(),
                externals: BTreeSet::from([external]),
                ..Session::default()
            });
            assert_eq!(
                crate::command(&["KNOWN"], &root, &mut session).unwrap(),
                expected
            );
            if admit {
                assert_eq!(
                    crate::command(&["LEAF", "test"], &root, &mut session).unwrap(),
                    "true"
                );
            }
            // Both a second LEAF and initial selection with a scoped consumer refuse.
            let error = crate::command(&["LEAF", "other"], &root, &mut session).unwrap_err();
            assert_eq!((error.op, error.errno), ("protocol", crate::EINVAL));
            assert_eq!(
                crate::command(&["KNOWN"], &root, &mut session).unwrap(),
                expected
            );
        }
    }

    #[test]
    fn registration_classifies_the_owned_consumer_before_sample() {
        let root = Dir::root().unwrap();
        for marked_external in [true, false] {
            let mut command = Command::new("/usr/bin/cat");
            command.env_clear().env("QUALIFICATION_TEST", "registered");
            if marked_external {
                command.env("YTDLP_QUALIFICATION_EXTERNAL", "1");
            }
            let (mut output, writer) = UnixStream::pair().unwrap();
            output
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut child = FixtureChild {
                process: command
                    .stdin(Stdio::piped())
                    .stdout(OwnedFd::from(writer))
                    .spawn()
                    .unwrap(),
            };
            drop(command);
            // An echo proves this generation is serving input before REGISTER.
            // Keep its stdin open through both admission policies.
            child
                .process
                .stdin
                .as_mut()
                .unwrap()
                .write_all(b"R")
                .unwrap();
            let mut echo = [0];
            output
                .read_exact(&mut echo)
                .expect("consumer readiness echo");
            assert_eq!(echo, *b"R", "unexpected consumer readiness echo");
            let pid = child.process.id();
            let start = stat(&root, pid, None).unwrap().start;
            for allow_external in [true, false] {
                let mut session = Some(Session::new(
                    b"QUALIFICATION_TEST=registered".to_vec(),
                    allow_external,
                ));
                let registered = session
                    .as_mut()
                    .unwrap()
                    .register(&root, pid, start, "REGISTER")
                    .unwrap();
                assert!(
                    registered,
                    "ready consumer registration refused (external={marked_external}, allow_external={allow_external}, child={:?})",
                    child.process.try_wait()
                );
                let omitted = allow_external && marked_external;
                let known = crate::command(&["KNOWN"], &root, &mut session).unwrap();
                let leaf = crate::command(&["LEAF", "test"], &root, &mut session);
                if omitted {
                    assert_eq!(known, "[]");
                    assert_eq!(leaf.unwrap(), "true");
                } else {
                    assert_eq!(known, format!("[[{pid},{start}]]"));
                    let fault = leaf.unwrap_err();
                    assert_eq!((fault.op, fault.errno), ("protocol", crate::EINVAL));
                }
                session.unwrap().close().unwrap();
            }
            drop(child.process.stdin.take());
            assert_eq!(child.process.wait().unwrap().code(), Some(0));
        }
        root.close().unwrap();
    }

    #[test]
    fn cmdline_open_esrch_requires_a_bound_exit_or_an_actual_read() {
        let (root, group, mut child) = fixture();
        let first = Fault::new("cmdline_open", ESRCH);
        let mut wrong = group.row().unwrap();
        wrong.start += 1;
        assert_eq!(
            group
                .after_open_error(
                    first.clone(),
                    &group.dir,
                    wrong,
                    None,
                    &Cell::new(false),
                    None
                )
                .unwrap_err(),
            first
        );
        for (operation, errno) in [
            ("cmdline_open", 13),
            ("cmdline_open", 1),
            ("cmdline_open", EIO),
            ("cmdline_read", ESRCH),
            ("environ_open", ESRCH),
        ] {
            let refusal = Fault::new(operation, errno);
            let error = group.inspect(None, |_| Err(refusal.clone())).err().unwrap();
            assert_eq!(
                (error.sequence, error.op, error.errno),
                (refusal.sequence, operation, errno)
            );
        }
        let (state, seen, gap) = group.inspect(None, |_| Err(first.clone())).unwrap();
        assert!(matches!(state, State::Live(_)));
        assert!(seen.unwrap().found);
        assert!(!gap);

        // Only the fixture owner releases and reaps. The known pidfd was
        // acquired before this injected first-open error.
        let (state, seen, gap) = group
            .inspect(None, |_| {
                drop(child.process.stdin.take());
                assert_eq!(child.process.wait().unwrap().code(), Some(37));
                Err(first.clone())
            })
            .unwrap();
        assert!(matches!(state, State::Gone));
        assert!(seen.is_none() && gap);
        group.close().unwrap();
        root.close().unwrap();
    }

    #[test]
    fn held_cmdline_read_after_reap_preserves_both_the_failure_and_received_url() {
        // The test owns the child and collects its status. The observer owns
        // only the bound generation and must never credit an unread tail.
        for prefix in [false, true] {
            let (root, group, mut child) = fixture();
            let mut file =
                std::fs::File::open(format!("/proc/{}/cmdline", child.process.id())).unwrap();
            let mut bytes = Vec::new();
            let key = group.key;
            let mut sampled_row = group.row().unwrap();
            let mut session = Session::default();
            session.groups.insert(key.0, group);
            let group = &session.groups[&key.0];
            // Limit the first native read to one fixed, nonprivate command line.
            // Release the owner on the following read and use the same open file.
            struct GatedRead<F>(F);
            impl<F: FnMut(&mut [u8]) -> io::Result<usize>> Read for GatedRead<F> {
                fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
                    self.0(buf)
                }
            }
            let mut first = true;
            let mut reader = GatedRead(|buf: &mut [u8]| {
                if first && prefix {
                    first = false;
                } else {
                    drop(child.process.stdin.take());
                    assert_eq!(child.process.wait().unwrap().code(), Some(37));
                }
                file.read(buf)
            });
            let failure = group
                .inspect(None, |_| {
                    let result = crate::linux::read_arguments(&mut reader, &mut bytes, MEMORY_MAX);
                    observe_arguments(&bytes, result, &group.url_observed, None)
                })
                .err()
                .unwrap();
            assert_eq!((failure.op, failure.errno), ("cmdline_read", ESRCH));
            let detail = failure.cmdline.as_ref().unwrap();
            assert_eq!(detail.attempt, if prefix { 2 } else { 1 });
            assert_eq!(detail.prefix_bytes, bytes.len());
            assert_eq!(detail.pidfd, Some(PidEvent::HungUp));
            assert_eq!(group.url_observed.get(), prefix);
            session.sample(&root).unwrap();
            assert_eq!(session.leaks.contains(&key), prefix);
            session.failure = Some(failure.clone());
            assert_eq!(session.sample(&root).unwrap_err(), failure);
            assert_eq!(
                session.url_findings_json(),
                if prefix {
                    format!("[[{},{}]]", key.0, key.1)
                } else {
                    "[]".into()
                }
            );
            assert!(
                session
                    .cmdline_failure_json()
                    .contains("\"pidfd\":\"hung_up\"")
            );
            let packet = session.cmdline_failure_json();
            assert!(packet.contains("\"sampled_exiting\":false"));
            assert!(b"RSD".iter().any(|state| {
                packet.contains(&format!("\"sampled_state\":\"{}\"", char::from(*state)))
            }));
            for (task_state, flags, expected) in [
                (
                    b'D',
                    4 | 0x400,
                    "\"sampled_state\":\"D\",\"sampled_exiting\":true",
                ),
                (
                    b'T',
                    0x400,
                    "\"sampled_state\":\"T\",\"sampled_exiting\":false",
                ),
            ] {
                sampled_row.state = task_state;
                sampled_row.flags = flags;
                let mut changed = failure.clone();
                changed.cmdline.as_mut().unwrap().record_sample(sampled_row);
                session.failure = Some(changed);
                assert!(session.cmdline_failure_json().contains(expected));
            }
            session.close().unwrap();
            root.close().unwrap();
        }
    }

    #[test]
    fn stat_disappearance_requires_bound_exit_or_one_complete_recheck() {
        let (root, group, mut child) = fixture();
        let ops = &["stat", "inventory"];
        let retried = Cell::new(false);
        let ready = || group.fd.ready();
        let first = Fault::new("stat", ENOENT);
        let observed = recheck(first.clone(), ops, &retried, ready, || group.row()).unwrap();
        assert_eq!(observed.unwrap().start, group.key.1);
        assert!(retried.get());
        let unresolved = recheck::<Row>(first.clone(), ops, &retried, ready, || unreachable!());
        assert_eq!(unresolved.err().unwrap(), first);

        for errno in [1, 13, EIO] {
            let error = Fault::new("stat", errno);
            let result = recheck::<Row>(
                error.clone(),
                ops,
                &Cell::new(false),
                || unreachable!(),
                || unreachable!(),
            );
            assert_eq!(result.err().unwrap(), error);
        }
        // Put the owner-controlled exit between this sample's first poll and a
        // stat access on the pinned directory. The errno comes from procfs.
        let sampled = group
            .inspect(None, |dir| {
                drop(child.process.stdin.take());
                let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
                while !ready().unwrap() {
                    assert!(std::time::Instant::now() < deadline);
                    std::thread::yield_now();
                }
                assert!(matches!(
                    group.inspect(None, |_| unreachable!()).unwrap(),
                    (State::Terminated, None, false)
                ));
                assert_eq!(child.process.wait().unwrap().code(), Some(37));
                let failure = dir.row().err().unwrap();
                assert_eq!(failure.op, "stat");
                assert!(failure.vanished());
                Err(failure)
            })
            .unwrap();
        assert!(matches!(sampled, (State::Gone, None, true)));
        assert!(matches!(
            group.inspect(None, |_| unreachable!()).unwrap(),
            (State::Gone, None, false)
        ));
        group.close().unwrap();
        root.close().unwrap();
    }

    #[test]
    fn observed_url_and_first_refusal_survive_later_group_exit() {
        let (root, group, mut child) = fixture();
        let mut session = Session::default();
        let identity = group.key;
        session.groups.insert(identity.0, group);
        session.sample(&root).unwrap();
        assert!(session.leaks.contains(&identity));
        // An incorrect generation must fail even after a previous good sample.
        session.groups.get_mut(&identity.0).unwrap().key.1 += 1;
        let first = session.sample(&root).unwrap_err();
        assert_eq!((first.op, first.errno), ("identity", EIO));
        drop(child.process.stdin.take());
        assert_eq!(child.process.wait().unwrap().code(), Some(37));
        assert_eq!(session.sample(&root).unwrap_err(), first);
        assert!(session.leaks.contains(&identity));
        session.close().unwrap();
        root.close().unwrap();
    }
}
