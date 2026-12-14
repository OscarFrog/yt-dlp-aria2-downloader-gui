// SPDX-License-Identifier: MIT
//! Fedora x86_64 kernel references. No interface for signaling or waiting.
use std::ffi::{CStr, CString, c_int, c_short};
use std::fs::{self, File};
use std::io::{self, Read};
use std::os::fd::{AsFd, AsRawFd, BorrowedFd, FromRawFd, IntoRawFd, OwnedFd};
use std::path::Path;

#[cfg(not(all(target_os = "linux", target_arch = "x86_64", target_env = "gnu")))]
compile_error!("qualification requires Fedora 45 x86_64");

const O_PATH_DIRECTORY: i32 = 0o10000000 | 0o200000;
const O_CLOEXEC: i32 = 0o2000000;
const O_NOFOLLOW: i32 = 0o400000;
const PIDFD_THREAD: u32 = 0x80; // linux/pidfd.h: O_EXCL on x86_64
pub const ESRCH: i32 = 3;
pub const ENOENT: i32 = 2;
pub const EIO: i32 = 5;
pub const EINVAL: i32 = 22;
const LIMIT: i32 = 75;
#[repr(C)]
struct PollFd {
    fd: c_int,
    events: c_short,
    revents: c_short,
}
#[repr(C)]
struct Timespec {
    sec: i64,
    nsec: i64,
}

// SAFETY: the declarations and repr(C) layouts match the Linux x86_64 C ABI.
unsafe extern "C" {
    fn openat(fd: c_int, name: *const i8, flags: c_int, ...) -> c_int;
    fn pidfd_open(pid: c_int, flags: u32) -> c_int;
    fn close(fd: c_int) -> c_int;
    fn poll(fds: *mut PollFd, n: usize, timeout: c_int) -> c_int;
    fn clock_gettime(id: c_int, ts: *mut Timespec) -> c_int;
}

/// Only metadata from a failed argv read. The raw bytes never leave the observer.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CmdlineRead {
    pub attempt: u32,
    pub prefix_bytes: usize,
    pub sampled: Option<(u8, bool)>,
    pub pidfd: Option<PidEvent>,
}

impl CmdlineRead {
    pub fn record_sample(&mut self, row: Row) {
        self.sampled = Some((row.state, row.exiting()));
    }
}

/// Bounded causes from one failed read of the delegated cgroup membership.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MembershipRead {
    pub stage: &'static str,
    pub operation: &'static str,
    pub errno: i32,
    pub read_close_failed: bool,
    pub release_errno: Option<i32>,
    pub both_releases_failed: bool,
}

impl MembershipRead {
    pub fn from_fault(stage: &'static str, read: &Fault, release: Option<&Fault>) -> Box<Self> {
        Box::new(Self {
            stage,
            operation: read.op,
            errno: read.errno,
            read_close_failed: read.op == "close" || read.secondary_close,
            release_errno: release.map(|error| error.errno),
            both_releases_failed: release.is_some_and(|error| error.secondary_close),
        })
    }
}

/// Stat read during group binding. Cgroup candidate admission exports the ordinal.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum GroupStatRead {
    Initial = 1,
    BeforePidfd = 2,
    AfterPidfd = 3,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fault {
    pub sequence: u64,
    pub errno: i32,
    pub op: &'static str,
    pub phase: &'static str,
    pub pid: u32,
    pub tid: u32,
    pub start: u64,
    pub task_start: u64,
    pub source: &'static str,
    pub secondary_close: bool,
    pub cmdline: Option<Box<CmdlineRead>>,
    pub membership: Option<Box<MembershipRead>>,
    pub registered_group_read: Option<GroupStatRead>,
    pub descendant_repoll_errno: Option<i32>,
}
pub type Result<T> = std::result::Result<T, Fault>;
impl Fault {
    pub fn new(op: &'static str, errno: i32) -> Self {
        use std::sync::atomic::{AtomicU64, Ordering};
        static NEXT: AtomicU64 = AtomicU64::new(0);
        Self {
            sequence: NEXT.fetch_add(1, Ordering::Relaxed),
            errno,
            op,
            phase: "query",
            pid: 0,
            tid: 0,
            start: 0,
            task_start: 0,
            source: "unknown",
            secondary_close: false,
            cmdline: None,
            membership: None,
            registered_group_read: None,
            descendant_repoll_errno: None,
        }
    }
    pub fn io(op: &'static str, e: io::Error) -> Self {
        Self::new(op, e.raw_os_error().unwrap_or(EIO))
    }
    pub fn vanished(&self) -> bool {
        self.op != "close" && !self.secondary_close && matches!(self.errno, ENOENT | ESRCH)
    }
    pub fn at(mut self, pid: u32, tid: u32, start: u64) -> Self {
        self.pid = pid;
        self.tid = tid;
        self.start = start;
        if pid == tid {
            self.task_start = start;
        }
        self
    }
    pub fn in_scope(mut self, phase: &'static str, source: &'static str) -> Self {
        self.phase = phase;
        self.source = source;
        self
    }
}
fn rawfd(op: &'static str, value: i32) -> Result<OwnedFd> {
    if value < 0 {
        return Err(Fault::io(op, io::Error::last_os_error()));
    }
    // SAFETY: called only with a newly opened descriptor, exactly once.
    Ok(unsafe { OwnedFd::from_raw_fd(value) })
}
pub fn finish(fd: OwnedFd) -> Result<()> {
    // SAFETY: ownership moves out of OwnedFd exactly once. Linux close is not retried.
    if unsafe { close(fd.into_raw_fd()) } == 0 {
        Ok(())
    } else {
        Err(Fault::io("close", io::Error::last_os_error()))
    }
}
pub fn checked<T>(result: Result<T>, closed: Result<()>) -> Result<T> {
    match (result, closed) {
        (Err(mut first), Err(_)) => {
            first.secondary_close = true;
            Err(first)
        }
        (Err(first), _) => Err(first),
        (Ok(_), Err(close)) => Err(close),
        (Ok(value), Ok(())) => Ok(value),
    }
}
pub fn monotonic() -> Result<u64> {
    let mut t = Timespec { sec: 0, nsec: 0 };
    // SAFETY: t is a writable Linux timespec. CLOCK_MONOTONIC = 1.
    if unsafe { clock_gettime(1, &mut t) } != 0 {
        return Err(Fault::io("clock", io::Error::last_os_error()));
    }
    Ok(t.sec as u64 * 1_000_000_000 + t.nsec as u64)
}
pub struct Dir(OwnedFd);
impl Dir {
    pub fn root() -> Result<Self> {
        // SAFETY: absolute constant path, valid C string and no creation flags.
        rawfd("group_open", unsafe {
            openat(
                -100,
                c"/proc".as_ptr(),
                O_PATH_DIRECTORY | O_CLOEXEC | O_NOFOLLOW,
            )
        })
        .map(Self)
    }
    fn open(&self, name: &CStr, flags: i32, op: &'static str) -> Result<OwnedFd> {
        // SAFETY: name is a non-NUL component, the parent fd remains borrowed.
        rawfd(op, unsafe {
            openat(
                self.0.as_raw_fd(),
                name.as_ptr(),
                flags | O_CLOEXEC | O_NOFOLLOW,
            )
        })
    }
    pub fn dir(&self, name: &CStr, op: &'static str) -> Result<Self> {
        self.open(name, O_PATH_DIRECTORY, op).map(Self)
    }
    pub fn id(&self, id: u32, op: &'static str) -> Result<Self> {
        self.dir(&CString::new(id.to_string()).expect("decimal pid"), op)
    }
    pub fn ids(&self) -> Result<Vec<u32>> {
        let path = format!("/proc/self/fd/{}", self.0.as_raw_fd());
        let mut ids = Vec::new();
        for entry in fs::read_dir(path).map_err(|e| Fault::io("inventory", e))? {
            let entry = entry.map_err(|e| Fault::io("inventory", e))?;
            if let Some(id) = entry
                .file_name()
                .to_str()
                .and_then(|v| v.parse::<u32>().ok())
            {
                ids.push(id);
            }
        }
        ids.sort_unstable();
        Ok(ids)
    }
    pub fn read(
        &self,
        path: &CStr,
        open_op: &'static str,
        read_op: &'static str,
        max: usize,
    ) -> Result<Vec<u8>> {
        let mut f = File::from(self.open(path, 0, open_op)?);
        #[cfg(test)]
        if path == c"stat" {
            tests::STAT_OPENS.set(tests::STAT_OPENS.get() + 1);
        }
        let mut bytes = Vec::new();
        let result = f
            .by_ref()
            .take(max as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(|e| Fault::io(read_op, e))
            .and_then(|n| {
                if n > max {
                    Err(Fault::new("limit", LIMIT))
                } else {
                    Ok(bytes)
                }
            });
        checked(result, finish(f.into()))
    }
    pub fn cmdline(&self, bytes: &mut Vec<u8>, max: usize) -> Result<()> {
        let mut file = File::from(self.open(c"cmdline", 0, "cmdline_open")?);
        checked(read_arguments(&mut file, bytes, max), finish(file.into()))
    }
    pub fn thread_membership(&self, pid: u32, tid: u32) -> Result<()> {
        let data = self.read(c"status", "status", "status", 16384)?;
        let field = |prefix: &[u8]| {
            let mut records = data
                .split(|&b| b == b'\n')
                .filter_map(|s| s.strip_prefix(prefix));
            let value = records
                .next()
                .and_then(|s| std::str::from_utf8(s).ok()?.trim().parse::<u32>().ok());
            (records.next().is_none()).then_some(value).flatten()
        };
        if field(b"Tgid:") == Some(pid) && field(b"Pid:") == Some(tid) {
            Ok(())
        } else {
            Err(Fault::new("identity", EIO))
        }
    }
    /// Read one anchored stat file for a leader attributed by the caller.
    pub fn generation(&self, pid: u32) -> Result<Option<u64>> {
        let group = match self.id(pid, "group_open") {
            Err(error) if error.vanished() => return Ok(None),
            result => result?,
        };
        let generation = group
            .read(
                c"stat",
                "generation_stat_open",
                "generation_stat_read",
                16384,
            )
            .and_then(|bytes| parse_generation(&bytes, pid));
        checked(generation, group.close()).map(Some)
    }
    pub fn row(&self) -> Result<Row> {
        self.read_row(None)
    }
    /// Keep QUIESCENT refusals distinct from census and admission failures.
    pub fn quiescent_row(&self, pid: u32, read: GroupStatRead) -> Result<Row> {
        self.read_row(Some(pid)).map_err(|mut first| {
            // Only static operation names cross the wire, never the field contents.
            macro_rules! at_read {
                ($cause:literal) => {
                    match read {
                        GroupStatRead::Initial => concat!("quiescent_initial_", $cause),
                        GroupStatRead::BeforePidfd => concat!("quiescent_before_pidfd_", $cause),
                        GroupStatRead::AfterPidfd => concat!("quiescent_after_pidfd_", $cause),
                    }
                };
            }
            first.op = match first.op {
                "snapshot_group_missing" => at_read!("missing"),
                "snapshot_group_syntax" => at_read!("syntax"),
                "snapshot_group_range" => at_read!("range"),
                "snapshot_group_negative" => at_read!("negative"),
                "snapshot_group_sentinel" => at_read!("sentinel"),
                _ => return first,
            };
            first
        })
    }
    pub fn registered_row(&self, pid: u32, read: GroupStatRead) -> Result<Row> {
        self.read_row(Some(pid)).map_err(|mut first| {
            first.op = match first.op {
                "snapshot_group_missing" => "registered_group_missing",
                "snapshot_group_syntax" => "registered_group_syntax",
                "snapshot_group_range" => "registered_group_range",
                "snapshot_group_negative" => "registered_group_negative",
                "snapshot_group_sentinel" => "registered_group_sentinel",
                _ => return first,
            };
            first.registered_group_read = Some(read);
            first
        })
    }
    pub fn read_row(&self, snapshot_pid: Option<u32>) -> Result<Row> {
        Row::parse_fields(&self.read(c"stat", "stat", "stat", 16384)?, snapshot_pid)
    }
    pub fn close(self) -> Result<()> {
        finish(self.0)
    }
}

/// Read through an actual EOF. Keep received bytes even when a later read fails.
pub fn read_arguments(reader: &mut impl Read, bytes: &mut Vec<u8>, max: usize) -> Result<()> {
    // Read straight into the result. In particular, do not copy a short
    // prefix before asking procfs for EOF while the task may be reaped.
    bytes.clear();
    let mut used = 0;
    let mut attempt = 0_u32;
    loop {
        if used == bytes.len() {
            let room = 4096.min((max - used).saturating_add(1));
            bytes.resize(used + room, 0);
        }
        attempt = attempt.saturating_add(1);
        match reader.read(&mut bytes[used..]) {
            Ok(0) => {
                bytes.truncate(used);
                return Ok(());
            }
            Ok(n) if n > bytes.len() - used => {
                bytes.truncate(used);
                return Err(Fault::new("cmdline_read", EIO));
            }
            Ok(n) => {
                used += n;
                if used > max {
                    bytes.truncate(used);
                    return Err(Fault::new("limit", LIMIT));
                }
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => {
                bytes.truncate(used);
                let mut fault = Fault::io("cmdline_read", e);
                fault.cmdline = Some(Box::new(CmdlineRead {
                    attempt,
                    prefix_bytes: bytes.len(),
                    sampled: None,
                    pidfd: None,
                }));
                return Err(fault);
            }
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Row {
    pub pid: u32,
    pub state: u8,
    pub parent: u32,
    pub group: u32,
    pub session: u32,
    pub start: u64,
    pub flags: u64,
}
impl Row {
    #[cfg(test)]
    fn parse(bytes: &[u8]) -> Result<Self> {
        Self::parse_fields(bytes, None)
    }
    fn parse_fields(bytes: &[u8], snapshot_pid: Option<u32>) -> Result<Self> {
        fn number<T: std::str::FromStr>(field: Option<&str>, operation: &'static str) -> Result<T> {
            field
                .and_then(|value| value.parse().ok())
                .ok_or_else(|| Fault::new(operation, EIO))
        }

        let layout = || Fault::new("stat_parse", EIO);
        let p = bytes.iter().position(|b| *b == b' ').ok_or_else(layout)?;
        let end = bytes.iter().rposition(|b| *b == b')').ok_or_else(layout)?;
        if bytes.get(p + 1) != Some(&b'(') || end <= p + 1 {
            return Err(layout());
        }
        let pid = number(std::str::from_utf8(&bytes[..p]).ok(), "stat_pid")?;
        let tail = std::str::from_utf8(&bytes[end + 1..]).map_err(|_| layout())?;
        let mut fields = tail.split_ascii_whitespace();
        let state = match fields.next().map(str::as_bytes) {
            Some([s]) if b"RSDTtWXxKPIwZ".contains(s) => *s,
            _ => return Err(Fault::new("stat_state", EIO)),
        };
        let parent = number(fields.next(), "stat_parent")?;
        let field = fields.next();
        let group = field
            .and_then(|text| text.parse::<u32>().ok())
            .ok_or_else(|| {
                let operation = snapshot_pid.map_or("stat_group", |pid| {
                    snapshot_group_operation(field, bytes, pid)
                });
                Fault::new(operation, EIO)
            })?;
        let session = number(fields.next(), "stat_session")?;
        let flags = number(fields.nth(2), "stat_flags")?;
        let _threads: u32 = number(fields.nth(10), "stat_threads")?;
        let start = number(fields.nth(1), "stat_start")?;
        Ok(Self {
            pid,
            state,
            parent,
            group,
            session,
            flags,
            start,
        })
    }
    pub fn zombie(self) -> bool {
        matches!(self.state, b'Z' | b'X' | b'x')
    }
    pub fn exiting(self) -> bool {
        self.flags & 4 != 0
    }
    pub fn json(self) -> String {
        format!(
            "{{\"start\":{},\"state\":\"{}\",\"parent\":{},\"group\":{},\"session\":{}}}",
            self.start, self.state as char, self.parent, self.group, self.session
        )
    }
}
/// Classify a failed census conversion from its original record. No membership
/// or disappearance is inferred, even for a complete no-sighand record.
fn snapshot_group_operation(field: Option<&str>, bytes: &[u8], pid: u32) -> &'static str {
    let Some(token) = field else {
        return "snapshot_group_missing";
    };
    if token == "-1" && parse_generation(bytes, pid).is_ok() {
        return "snapshot_group_sentinel";
    }
    if let Some(digits) = token.strip_prefix('-') {
        if !digits.is_empty()
            && digits.bytes().all(|b| b.is_ascii_digit())
            && digits.bytes().any(|b| b != b'0')
        {
            return "snapshot_group_negative";
        }
    } else {
        let digits = token.strip_prefix('+').unwrap_or(token);
        if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
            return "snapshot_group_range";
        }
    }
    "snapshot_group_syntax"
}

/// Validate a complete Linux x86_64 do_task_stat record before projecting field 22.
/// The opaque comm can contain arbitrary non-NUL bytes, including LF and ') '.
fn parse_generation(bytes: &[u8], pid: u32) -> Result<u64> {
    let layout = || Fault::new("stat_parse", EIO);
    let record = bytes.strip_suffix(b"\n").ok_or_else(layout)?;
    let begin = record
        .windows(2)
        .position(|s| s == b" (")
        .ok_or_else(layout)?;
    let end = record
        .windows(2)
        .rposition(|s| s == b") ")
        .ok_or_else(layout)?;
    if record.contains(&0) || end < begin + 2 || end - (begin + 2) > 64 {
        return Err(layout());
    }
    if pid == 0 || record[..begin] != *pid.to_string().as_bytes() {
        return Err(Fault::new("identity", EIO));
    }
    let suffix = std::str::from_utf8(&record[end + 2..]).map_err(|_| layout())?;
    let mut tokens = suffix.split(' ');
    match tokens.next().map(str::as_bytes) {
        Some([s]) if b"RSDTtXZPI".contains(s) => (),
        _ => return Err(Fault::new("stat_state", EIO)),
    }
    // Index by the kernel field number. An i128 holds every signed/unsigned
    // native value while checking the producer's widths before projection.
    let mut fields = [0_i128; 53];
    for (n, value) in fields.iter_mut().enumerate().skip(4) {
        let error = || {
            Fault::new(
                match n {
                    4 => "stat_parent",
                    5 => "stat_group",
                    6 => "stat_session",
                    9 => "stat_flags",
                    20 => "stat_threads",
                    22 => "stat_start",
                    _ => "stat_parse",
                },
                EIO,
            )
        };
        let token = tokens.next().ok_or_else(layout)?;
        let digits = token.strip_prefix('-').unwrap_or(token);
        if digits.is_empty()
            || !digits.bytes().all(|b| b.is_ascii_digit())
            || (digits.len() > 1 && digits.starts_with('0'))
            || token == "-0"
        {
            return Err(error());
        }
        *value = token.parse().map_err(|_| error())?;
        let valid = match n {
            4..=8 | 38 | 39 | 52 => i32::try_from(*value).is_ok(),
            9 | 40 | 41 => u32::try_from(*value).is_ok(),
            16..=19 | 44 => i64::try_from(*value).is_ok(),
            20 => *value >= 0 && i32::try_from(*value).is_ok(),
            21 | 36 | 37 => *value == 0,
            _ => u64::try_from(*value).is_ok(),
        };
        if !valid {
            return Err(error());
        }
    }
    if tokens.next().is_some() {
        return Err(layout());
    }
    if fields[4] < 0 {
        return Err(Fault::new("stat_parent", EIO));
    }
    // Linux initializes these together before lock_task_sighand. The start
    // tick is computed independently. No ownership or group is inferred here.
    let no_sighand = (fields[4], fields[5], fields[6], fields[20]) == (0, -1, -1, 0);
    if !no_sighand && fields[5] < 0 {
        return Err(Fault::new("stat_group", EIO));
    }
    if !no_sighand && fields[6] < 0 {
        return Err(Fault::new("stat_session", EIO));
    }
    u64::try_from(fields[22])
        .ok()
        .filter(|start| *start > 0)
        .ok_or_else(|| Fault::new("stat_start", EIO))
}
pub struct PidFd(OwnedFd);
impl PidFd {
    pub fn bind(pid: u32, thread: bool) -> Result<Self> {
        // SAFETY: no pointers; the result is a new owned Linux pidfd.
        let fd = rawfd("pidfd_open", unsafe {
            pidfd_open(pid as c_int, if thread { PIDFD_THREAD } else { 0 })
        })?;
        let result = (|| {
            let mut s = Vec::new();
            let mut file = File::open(format!("/proc/self/fdinfo/{}", fd.as_raw_fd()))
                .map_err(|e| Fault::io("fdinfo", e))?;
            let content = file
                .by_ref()
                .take(4097)
                .read_to_end(&mut s)
                .map_err(|e| Fault::io("fdinfo", e));
            checked(content, finish(file.into()))?;
            match fdinfo_pid(&s)? {
                id if id == i64::from(pid) => Ok(()),
                // -1 is exposed after removal from this pid namespace. Readiness
                // alone never authenticates the requested numeric identity.
                -1 if events(fd.as_fd())? != PidEvent::Running => {
                    Err(Fault::new("pidfd_open", ESRCH))
                }
                _ => Err(Fault::new("fdinfo", EIO)),
            }
        })();
        if let Err(e) = result {
            return checked(Err(e), finish(fd));
        }
        Ok(Self(fd))
    }
    pub fn ready(&self) -> Result<bool> {
        Ok(self.event()? != PidEvent::Running)
    }
    pub fn event(&self) -> Result<PidEvent> {
        events(self.0.as_fd())
    }
    pub fn close(self) -> Result<()> {
        finish(self.0)
    }
}
fn fdinfo_pid(bytes: &[u8]) -> Result<i64> {
    let invalid = || Fault::new("fdinfo", EIO);
    if bytes.len() > 4096 || !bytes.ends_with(b"\n") {
        return Err(invalid());
    }
    let text = std::str::from_utf8(bytes).map_err(|_| invalid())?;
    let mut fields = text.lines().filter_map(|s| s.strip_prefix("Pid:"));
    let value = fields.next().and_then(|s| s.trim().parse::<i64>().ok());
    match (value, fields.next()) {
        (Some(id), None) if id == -1 || id > 0 => Ok(id),
        _ => Err(invalid()),
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PidEvent {
    Running,
    Exited,
    HungUp,
}
fn events(fd: BorrowedFd<'_>) -> Result<PidEvent> {
    let mut p = PollFd {
        fd: fd.as_raw_fd(),
        events: 1,
        revents: 0,
    };
    // SAFETY: one writable pollfd, borrowed live fd, zero timeout.
    let n = unsafe { poll(&mut p, 1, 0) };
    if n < 0 {
        return Err(Fault::io("poll", io::Error::last_os_error()));
    }
    poll_result(n, p.revents)
}
fn poll_result(n: i32, mask: i16) -> Result<PidEvent> {
    match (n, mask) {
        (0, 0) => Ok(PidEvent::Running),
        (1, 1) => Ok(PidEvent::Exited),  // POLLIN
        (1, 17) => Ok(PidEvent::HungUp), // POLLIN | POLLHUP
        _ => Err(Fault::new("poll", EIO)),
    }
}
pub fn platform() -> bool {
    fs::read_to_string(Path::new("/etc/os-release")).is_ok_and(|s| {
        let field = |key: &str| {
            s.lines()
                .filter_map(|l| l.strip_prefix(key))
                .next()
                .map(|v| v.trim_matches('"'))
        };
        field("ID=") == Some("fedora") && field("VERSION_ID=") == Some("45")
    })
}
#[cfg(test)]
mod tests {
    use super::*;

    std::thread_local! {
        // Count complete file acquisitions separately from partial reads of one open file.
        pub(super) static STAT_OPENS: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
    }
    #[test]
    fn short_argv_reads_continue_in_place_until_a_real_eof() {
        struct Short {
            calls: usize,
            buffers: [*const u8; 2],
        }
        impl Read for Short {
            fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
                assert!(!buf.is_empty());
                self.buffers[self.calls] = buf.as_ptr();
                self.calls += 1;
                if self.calls == 1 {
                    buf[..75].fill(b'x');
                    return Ok(75);
                }
                Ok(0)
            }
        }
        let mut reader = Short {
            calls: 0,
            buffers: [std::ptr::null(); 2],
        };
        let mut bytes = Vec::with_capacity(4096);
        read_arguments(&mut reader, &mut bytes, 4096).unwrap();
        assert_eq!(reader.calls, 2);
        assert_eq!(bytes, [b'x'; 75]);
        assert!(
            reader.buffers[0] == bytes.as_ptr(),
            "prefix used a staging buffer"
        );
        assert!(
            reader.buffers[1] == bytes[75..].as_ptr(),
            "EOF probe did not follow the prefix"
        );
    }

    #[test]
    fn argv_limit_keeps_the_received_prefix_and_one_overflow_byte() {
        for max in [0, 1, 4095, 4096, 4097, 8192] {
            let input = vec![b'x'; max + 2];
            let mut bytes = vec![b'z'; 23];
            read_arguments(&mut &input[..max], &mut bytes, max).unwrap();
            assert_eq!(bytes, input[..max]);
            let error = read_arguments(&mut input.as_slice(), &mut bytes, max).unwrap_err();
            assert_eq!((error.op, error.errno), ("limit", LIMIT));
            assert_eq!(bytes, input[..=max]);
        }
    }

    #[test]
    fn stat_refusals_identify_the_field_without_disclosing_its_content() {
        let fields = [
            "S", "1", "2", "3", "0", "-1", "4", "0", "0", "0", "0", "0", "0", "0", "0", "0", "0",
            "1", "0", "17",
        ];
        let format = |pid: &str, items: &[&str]| format!("{pid} (test ) name) {}", items.join(" "));
        let valid = Row::parse(format("42", &fields).as_bytes()).unwrap();
        assert_eq!(
            (
                valid.pid,
                valid.parent,
                valid.group,
                valid.session,
                valid.flags,
                valid.start
            ),
            (42, 1, 2, 3, 4, 17)
        );
        for (index, op) in [
            (0, "stat_state"),
            (1, "stat_parent"),
            (2, "stat_group"),
            (3, "stat_session"),
            (6, "stat_flags"),
            (17, "stat_threads"),
            (19, "stat_start"),
        ] {
            let mut changed = fields;
            changed[index] = "-1";
            let failure = Row::parse(format("42", &changed).as_bytes()).unwrap_err();
            assert_eq!((failure.op, failure.errno), (op, EIO));
        }
        assert_eq!(
            Row::parse(format("?", &fields).as_bytes()).unwrap_err().op,
            "stat_pid"
        );
        assert_eq!(Row::parse(b"").unwrap_err().op, "stat_parse");
    }

    fn snapshot_model_path(purpose: &str) -> std::path::PathBuf {
        use std::os::unix::fs::MetadataExt;
        let base = std::path::PathBuf::from(
            std::env::var_os("CARGO_TARGET_DIR")
                .expect("the qualification builder provides its private target directory"),
        );
        let info = fs::symlink_metadata(&base).unwrap();
        assert!(base.is_absolute() && base.canonicalize().unwrap() == base && info.is_dir());
        assert_eq!(info.mode() & 0o7777, 0o700);
        assert_eq!(info.uid(), fs::metadata("/proc/self").unwrap().uid());
        let pid = std::process::id();
        base.join(format!("snapshot-{purpose}-{pid}-{}", monotonic().unwrap()))
    }

    // Catch unwinding before creating any entry below this private, exclusive
    // path. On cleanup follow only the model's anchored directory, then remove
    // its original name only if it still denotes that directory.
    fn with_snapshot_directory(path: &Path, body: impl FnOnce(&Dir, &Path)) {
        use std::os::unix::fs::{DirBuilderExt, MetadataExt};
        use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
        let pid = std::process::id();
        fs::DirBuilder::new().mode(0o700).create(path).unwrap();
        let opened = File::open(path);
        let root = match opened {
            Ok(file) => Dir(file.into()),
            Err(primary) => {
                // Nothing has been created inside the private directory.
                let _ = fs::remove_dir(path);
                panic!("cannot open the private fixture directory: {primary}");
            }
        };
        let anchor = std::path::PathBuf::from(format!("/proc/self/fd/{}", root.0.as_raw_fd()));
        let group = anchor.join(pid.to_string());
        let result = catch_unwind(AssertUnwindSafe(|| body(&root, &group)));
        let cleanup = (|| -> io::Result<()> {
            if let Ok(info) = fs::symlink_metadata(&group)
                && !info.is_dir()
            {
                return Err(io::Error::other("unexpected fixture group"));
            }
            let stat = group.join("stat");
            match fs::symlink_metadata(&stat) {
                Ok(info) if info.is_dir() => fs::remove_dir(stat)?,
                Ok(info) if info.is_file() => fs::remove_file(stat)?,
                Ok(_) => return Err(io::Error::other("unexpected fixture entry")),
                Err(error) if error.kind() == io::ErrorKind::NotFound => (),
                Err(error) => return Err(error),
            }
            match fs::remove_dir(&group) {
                Ok(()) => (),
                Err(error) if error.kind() == io::ErrorKind::NotFound => (),
                Err(error) => return Err(error),
            }
            let expected = fs::metadata(&anchor)?;
            let found = fs::symlink_metadata(path)?;
            if (expected.dev(), expected.ino()) != (found.dev(), found.ino()) {
                return Err(io::Error::other("private fixture directory replaced"));
            }
            fs::remove_dir(path)
        })();
        let closed = root.close();
        if let Err(primary) = result {
            if cleanup.is_err() || closed.is_err() {
                use std::io::Write;
                let _ = writeln!(io::stderr().lock(), "snapshot fixture cleanup also failed");
            }
            resume_unwind(primary);
        }
        cleanup.unwrap();
        closed.unwrap();
    }

    #[test]
    fn snapshot_fixture_cleans_its_known_entries_when_the_witness_panics() {
        for directory in [false, true] {
            let path = snapshot_model_path("cleanup");
            let result = std::panic::catch_unwind(|| {
                with_snapshot_directory(&path, |_, group| {
                    fs::create_dir(group).unwrap();
                    if directory {
                        fs::create_dir(group.join("stat")).unwrap();
                    } else {
                        fs::write(group.join("stat"), b"inert").unwrap();
                    }
                    std::panic::panic_any(17_u32);
                });
            });
            assert_eq!(result.unwrap_err().downcast_ref::<u32>(), Some(&17));
            assert_eq!(
                fs::symlink_metadata(path).unwrap_err().kind(),
                io::ErrorKind::NotFound
            );
        }
    }

    #[test]
    fn snapshot_group_refusals_use_only_the_first_record() {
        let pid = std::process::id();
        let path = snapshot_model_path("group");
        with_snapshot_directory(&path, |root, group| {
            fs::create_dir(group).unwrap();
            let stat_path = group.join("stat");
            let record = |group: &str, session: &str, count: &str, owner: u32| {
                let mut fields = ["0"; 50];
                fields[0] = "S";
                fields[2] = group;
                fields[3] = session;
                fields[5] = "-1";
                fields[17] = count;
                fields[19] = "17";
                format!("{owner} (fake ) name) {}\n", fields.join(" "))
            };
            let cases = [
                (format!("{pid} (fake) S 0\n"), "snapshot_group_missing"),
                (
                    record("not-a-number", "41", "1", pid),
                    "snapshot_group_syntax",
                ),
                (record("-1x", "41", "1", pid), "snapshot_group_syntax"),
                (record("-0", "41", "1", pid), "snapshot_group_syntax"),
                (record("4294967296", "41", "1", pid), "snapshot_group_range"),
                (
                    record("+4294967296", "41", "1", pid),
                    "snapshot_group_range",
                ),
                (record("-2", "41", "1", pid), "snapshot_group_negative"),
                (record("-1", "41", "1", pid), "snapshot_group_negative"),
                (record("-1", "-1", "1", pid), "snapshot_group_negative"),
                (record("-1", "-1", "0", pid + 1), "snapshot_group_negative"),
                (
                    record("-1", "-1", "0", pid).trim_end().to_owned(),
                    "snapshot_group_negative",
                ),
                (
                    record("-1", "-1", "0", pid).replace(" 0\n", " ?\n"),
                    "snapshot_group_negative",
                ),
                (record("-1", "-1", "0", pid), "snapshot_group_sentinel"),
            ];
            let mut observed = Vec::new();
            for (bytes, expected) in cases {
                fs::write(&stat_path, bytes).unwrap();
                STAT_OPENS.set(0);
                let census = crate::command(&["SNAPSHOT"], root, &mut None).unwrap_err();
                assert_eq!(STAT_OPENS.take(), 1, "SNAPSHOT stat opens");
                let stat =
                    crate::command(&["STAT", &pid.to_string()], root, &mut None).unwrap_err();
                assert_eq!(STAT_OPENS.take(), 1, "STAT stat opens");
                let member = crate::observe::check_leaf_member(root, pid, || {}).unwrap_err();
                assert_eq!(STAT_OPENS.take(), 1, "initial member stat opens");
                let query = crate::command(&["QUIESCENT", &pid.to_string(), "17"], root, &mut None)
                    .unwrap_err();
                assert_eq!(STAT_OPENS.take(), 1, "quiescence stat opens");
                let cause = expected.strip_prefix("snapshot_group_").unwrap();
                assert_eq!(query.op, format!("quiescent_initial_{cause}"));
                assert_eq!((query.errno, query.pid, query.start), (EIO, pid, 17));
                observed.push((expected, census, stat, member));
            }
            fs::write(&stat_path, record("41", "41", "1", pid)).unwrap();
            let admitted = crate::observe::snapshot(root).unwrap();
            // Use only the test process's own pidfd when the first two reads pass.
            let mut staged = Vec::new();
            for stage in 1..=3 {
                fs::write(&stat_path, record("41", "41", "1", pid)).unwrap();
                let count = std::cell::Cell::new(0);
                STAT_OPENS.set(0);
                let inject = || {
                    count.set(count.get() + 1);
                    if count.get() == stage {
                        fs::write(&stat_path, record("-1", "-1", "0", pid)).unwrap();
                    }
                };
                let observed = crate::observe::check_leaf_member(root, pid, inject);
                assert_eq!(STAT_OPENS.take(), stage as u64, "staged member stat opens");
                staged.push((stage, count.get(), observed.err()));

                fs::write(&stat_path, record("41", "41", "1", pid)).unwrap();
                count.set(0);
                let query = crate::observe::quiescent_with(root, pid, 17, inject).unwrap_err();
                let expected = match stage {
                    1 => "quiescent_initial_sentinel",
                    2 => "quiescent_before_pidfd_sentinel",
                    _ => "quiescent_after_pidfd_sentinel",
                };
                assert_eq!((count.get(), STAT_OPENS.take()), (stage, stage as u64));
                assert_eq!((query.op, query.errno), (expected, EIO));
            }
            fs::remove_file(&stat_path).unwrap();
            fs::create_dir(&stat_path).unwrap();
            let io_fault = crate::observe::snapshot(root).unwrap_err();
            assert_eq!((admitted[&pid].group, admitted[&pid].start), (41, 17));
            assert_eq!((io_fault.op, io_fault.errno), ("stat", 21));
            let member_io = crate::observe::check_leaf_member(root, pid, || {}).unwrap_err();
            assert_eq!((member_io.op, member_io.errno), ("stat", 21));
            assert_eq!(member_io.registered_group_read, None);
            for (stage, reached, failure) in staged {
                assert_eq!(reached, stage, "registered stat read {stage} did not run");
                let first = failure.expect("invalid registered stat granted a group");
                assert_eq!((first.op, first.errno), ("registered_group_sentinel", EIO));
                let serialized = crate::reply(&Err(first));
                crate::tests::assert_error_detail(
                    &serialized,
                    "registered_group_sentinel",
                    EIO,
                    Some(("registered_group_read", stage)),
                );
            }
            for (expected, census, stat, member) in observed {
                assert_eq!(
                    (census.op, census.errno, census.phase, census.source),
                    (expected, EIO, "query", "unknown")
                );
                assert_eq!(
                    (census.pid, census.tid, census.start, census.task_start),
                    (pid, pid, 0, 0)
                );
                assert_eq!((stat.op, stat.errno), ("stat_group", EIO));
                assert_eq!(
                    (census.registered_group_read, stat.registered_group_read),
                    (None, None)
                );
                let expected_member = expected.replacen("snapshot_", "registered_", 1);
                assert_eq!(member.op, expected_member);
                assert_eq!(member.errno, EIO);
                assert_eq!(member.registered_group_read, Some(GroupStatRead::Initial));
            }
        });
    }

    #[test]
    fn result_generation_accepts_only_the_kernel_sentinel_tuple() {
        let mut fields = ["0"; 50];
        fields[0] = "S";
        fields[2] = "41";
        fields[3] = "41";
        fields[5] = "-1";
        fields[17] = "1";
        fields[19] = "17";
        let record = |items: &[&str]| format!("42 (test ) name) {}\n", items.join(" "));
        let normal = record(&fields);
        assert_eq!(Row::parse(normal.as_bytes()).unwrap().start, 17);
        assert_eq!(parse_generation(normal.as_bytes(), 42).unwrap(), 17);
        fields[2] = "-1";
        fields[3] = "-1";
        fields[17] = "0";
        let unavailable = record(&fields);
        assert_eq!(
            Row::parse(unavailable.as_bytes()).unwrap_err().op,
            "stat_group"
        );
        assert_eq!(parse_generation(unavailable.as_bytes(), 42).unwrap(), 17);
        for (index, value) in [
            (1, "1"),
            (2, "1"),
            (3, "1"),
            (2, "-2"),
            (3, "-2"),
            (17, "1"),
            (2, "2147483648"),
            (5, "-2147483649"),
            (4, "+1"),
            (0, "?"),
            (6, "4294967296"),
            (18, "1"),
            (19, "0"),
            (19, "18446744073709551616"),
            (48, "?"),
            (48, "-1"),
            (49, "01"),
            (49, "-0"),
        ] {
            let mut malformed = fields;
            malformed[index] = value;
            assert!(parse_generation(record(&malformed).as_bytes(), 42).is_err());
        }
        assert!(parse_generation(unavailable.as_bytes(), 41).is_err());
        assert!(parse_generation(unavailable.trim_end().as_bytes(), 42).is_err());
        assert!(parse_generation(record(&fields[..49]).as_bytes(), 42).is_err());
        assert!(parse_generation(unavailable.replace('\n', " 0\n").as_bytes(), 42).is_err());
        let opaque = unavailable.replace("test ) name", "x) S 1 2\nq");
        let mut bytes = opaque.into_bytes();
        bytes[4] = 255;
        assert_eq!(parse_generation(&bytes, 42).unwrap(), 17);
        bytes[4] = 0;
        assert!(parse_generation(&bytes, 42).is_err());
    }

    #[test]
    fn generation_distinguishes_stat_open_and_read_after_group_admission() {
        let pid = std::process::id();
        let model = snapshot_model_path("generation");
        with_snapshot_directory(&model, |root, group| {
            assert_eq!(root.generation(pid).unwrap(), None);
            fs::create_dir(group).unwrap();
            let path = group.join("stat");
            let missing = root.generation(pid).unwrap_err();
            assert_eq!(
                (missing.op, missing.errno),
                ("generation_stat_open", ENOENT)
            );
            // A directory opens read-only on Linux, but read(2) fails with EISDIR.
            fs::create_dir(&path).unwrap();
            let unreadable = root.generation(pid).unwrap_err();
            assert_eq!(
                (unreadable.op, unreadable.errno),
                ("generation_stat_read", 21)
            );
            fs::remove_dir(&path).unwrap();
            let mut fields = ["0"; 50];
            fields[..4].copy_from_slice(&["S", "1", "1", "1"]);
            fields[17] = "1";
            for (tick, expected) in [("17", 17), ("29", 29)] {
                fields[19] = tick;
                fs::write(&path, format!("{pid} (fixture) {}\n", fields.join(" "))).unwrap();
                assert_eq!(root.generation(pid).unwrap(), Some(expected));
            }
            fs::copy("/proc/self/stat", &path).unwrap();
            let proc = Dir::root().unwrap();
            let start = crate::observe::stat(&proc, pid, None).unwrap().start;
            assert_eq!(root.generation(pid).unwrap(), Some(start));
            assert_eq!(proc.generation(pid).unwrap(), Some(start));
            proc.close().unwrap();
        });
    }

    #[test]
    fn fdinfo_refuses_aliases() {
        assert_eq!(fdinfo_pid(b"Pid:\t42\n"), Ok(42));
        assert_eq!(fdinfo_pid(b"Pid: -1\n"), Ok(-1));
        for x in [
            b"Pid: 0\n".as_slice(),
            b"Pid: 42",
            b"Pid: 42\nPid: 42\n",
            b"",
        ] {
            assert_eq!(fdinfo_pid(x).unwrap_err().errno, EIO);
        }
    }
    #[test]
    fn hangup_and_poll_faults_are_not_group_exit() {
        for mask in [0, 4, 8, 9, 16, 32] {
            assert_eq!(poll_result(1, mask).unwrap_err().errno, EIO);
        }
        assert_eq!(poll_result(1, 1), Ok(PidEvent::Exited));
        assert_eq!(poll_result(1, 17), Ok(PidEvent::HungUp));
        assert_eq!(poll_result(0, 0), Ok(PidEvent::Running));
    }
    #[test]
    fn actual_kernel_references() {
        let pid = std::process::id();
        let group = PidFd::bind(pid, false).unwrap();
        let fd = PidFd::bind(pid, true).unwrap();
        assert!(!group.ready().unwrap() && !fd.ready().unwrap());
        group.close().unwrap();
        fd.close().unwrap();
    }
    #[test]
    fn a_thread_becomes_ready_while_its_group_stays_alive() {
        use std::sync::mpsc;
        // SAFETY: gettid takes no argument and returns the calling task's TID.
        unsafe extern "C" {
            fn gettid() -> i32;
        }
        let (root, task, group, thread) = std::thread::scope(|scope| {
            let (announce, tid) = mpsc::channel();
            let (release, gate) = mpsc::channel();
            let worker = scope.spawn(move || {
                // SAFETY: gettid has no preconditions and returns this live thread’s TID.
                if announce.send(unsafe { gettid() } as u32).is_ok() {
                    let _ = gate.recv();
                }
            });
            let tid = tid.recv_timeout(std::time::Duration::from_secs(5)).unwrap();
            let pid = std::process::id();
            assert_ne!(pid, tid);
            let root = Dir::root().unwrap();
            let task = root
                .id(pid, "group_open")
                .unwrap()
                .dir(c"task", "inventory")
                .unwrap()
                .id(tid, "thread_open")
                .unwrap();
            task.thread_membership(pid, tid).unwrap();
            assert_eq!(task.thread_membership(tid, pid).unwrap_err().errno, EIO);
            let group = PidFd::bind(pid, false).unwrap();
            let thread = PidFd::bind(tid, true).unwrap();
            assert_eq!(thread.ready(), Ok(false));
            release.send(()).unwrap();
            worker.join().unwrap();
            (root, task, group, thread)
        });
        let mut p = PollFd {
            fd: thread.0.as_raw_fd(),
            events: 1,
            revents: 0,
        };
        // SAFETY: one writable pollfd borrowing a live test-owned reference.
        let n = unsafe { poll(&mut p, 1, 3000) };
        assert_ne!(poll_result(n, p.revents).unwrap(), PidEvent::Running);
        assert_eq!(group.ready(), Ok(false));
        thread.close().unwrap();
        group.close().unwrap();
        task.close().unwrap();
        root.close().unwrap();
    }
    #[test]
    fn incomplete_reads_and_denials_are_never_exit_open_gaps() {
        assert!(Fault::new("group_open", ESRCH).vanished());
        assert!(!Fault::new("cmdline_open", EIO).vanished());
    }
    #[test]
    fn disappearance_requires_successful_cleanup() {
        for errno in [ENOENT, ESRCH] {
            assert!(!Fault::new("close", errno).vanished());
            let first = Fault::new("stat", errno);
            let clean = checked::<()>(Err(first.clone()), Ok(())).unwrap_err();
            assert!(clean.vanished());
            let double =
                checked::<()>(Err(first.clone()), Err(Fault::new("close", EIO))).unwrap_err();
            assert_eq!(double.sequence, first.sequence);
            assert_eq!((double.op, double.errno), ("stat", errno));
            assert!(double.secondary_close);
            assert!(!double.vanished());
        }
    }
    #[test]
    fn first_error_survives_close() {
        let e = Fault::new("environ_read", 13);
        let error = checked::<()>(Err(e.clone()), Err(Fault::new("close", EIO))).unwrap_err();
        assert_eq!((error.errno, error.op), (e.errno, e.op));
        assert!(error.secondary_close);
        assert!(checked(Ok(()), Err(Fault::new("close", EIO))).is_err());
    }
}
