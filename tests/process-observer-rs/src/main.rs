// SPDX-License-Identifier: MIT
//! Persistent qualification observer. Private, bounded requests over anonymous pipes.
mod linux;
mod observe;
use linux::{Dir, EINVAL, Fault, Result};
use observe::{EngineQuery, Session, quiescent, rows_json, snapshot, stat, token};
use std::io::{self, BufRead, Read, Write};

fn invalid() -> Fault {
    Fault::new("protocol", EINVAL).in_scope("protocol", "unknown")
}
fn pid(text: &str) -> Result<u32> {
    text.parse::<u32>()
        .ok()
        .filter(|n| *n > 0 && *n <= i32::MAX as u32)
        .ok_or_else(invalid)
}
fn start(text: &str) -> Result<u64> {
    text.parse::<u64>().map_err(|_| invalid())
}
fn marker(hex: &str) -> Result<Vec<u8>> {
    let bytes = unhex(hex)?;
    let Some(eq) = bytes.iter().position(|b| *b == b'=') else {
        return Err(invalid());
    };
    if eq == 0 || eq + 1 == bytes.len() || bytes.contains(&0) {
        return Err(invalid());
    }
    Ok(bytes)
}
fn unhex(hex: &str) -> Result<Vec<u8>> {
    if !hex.len().is_multiple_of(2)
        || hex.len() > 8192
        || !hex.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err(invalid());
    }
    Ok((0..hex.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).expect("checked hexadecimal"))
        .collect())
}
fn command(cmd: &[&str], root: &Dir, session: &mut Option<Session>) -> Result<String> {
    match cmd {
        ["INIT", key, allow @ ("0" | "1")] if session.is_none() => {
            *session = Some(Session::new(marker(key)?, *allow == "1"));
            Ok("true".into())
        }
        ["LEAF", label]
            if !label.is_empty()
                && label.len() <= 32
                && label
                    .bytes()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-') =>
        {
            let session = session.as_mut().ok_or_else(invalid)?;
            if session.leaf.is_some() || session.has_scoped_known() {
                return Err(invalid());
            }
            session.leaf = Some((*label).to_owned());
            Ok("true".into())
        }
        ["CMDLINE_FAILURE"] => Ok(session.as_ref().ok_or_else(invalid)?.cmdline_failure_json()),
        ["URL_FINDINGS"] => Ok(session.as_ref().ok_or_else(invalid)?.url_findings_json()),
        ["KNOWN"] => Ok(session.as_ref().ok_or_else(invalid)?.known_json()),
        ["SAMPLE"] => session.as_mut().ok_or_else(invalid)?.sample(root),
        ["SAMPLE_RESULT", path] | ["SAMPLE_RESULT", path, _] => {
            let path = unhex(path)?;
            let admitted = cmd.get(2).map(|raw| unhex(raw)).transpose()?;
            if !path.starts_with(b"/")
                || !path.ends_with(b"/download-video.sh")
                || path.contains(&0)
                || admitted.as_ref().is_some_and(|v| {
                    !v.starts_with(b"/") || !v.ends_with(b"/result.txt") || v.contains(&0)
                })
            {
                return Err(invalid());
            }
            session.as_mut().ok_or_else(invalid)?.sample_for_engine(
                root,
                Some(EngineQuery {
                    script: &path,
                    admitted: admitted.as_deref(),
                }),
            )
        }
        ["SNAPSHOT"] => Ok(format!("{{{}}}", rows_json(&snapshot(root)?))),
        ["STAT", group, "GENERATION"] => {
            let id = pid(group)?;
            Ok(root
                .generation(id)
                .map_err(|e| e.at(id, id, 0))?
                .map_or_else(|| "null".into(), |start| start.to_string()))
        }
        ["STAT", group] | ["STAT", group, _] => {
            let id = pid(group)?;
            let tid = cmd.get(2).map(|v| pid(v)).transpose()?;
            match stat(root, id, tid) {
                Ok(row) => Ok(row.json()),
                Err(e) if e.vanished() => Ok("null".into()),
                Err(e) => Err(e.at(id, tid.unwrap_or(id), 0)),
            }
        }
        ["TOKEN", group, key] => {
            let id = pid(group)?;
            Ok(token(root, id, &marker(key)?)
                .map_err(|e| e.at(id, id, 0))?
                .to_string())
        }
        ["QUIESCENT", group, tick] => {
            let id = pid(group)?;
            let tick = start(tick)?;
            Ok(quiescent(root, id, tick)
                .map_err(|e| e.at(id, id, tick))?
                .to_string())
        }
        [verb @ ("REGISTER" | "ROOT" | "CHILD"), group, tick] => {
            let id = pid(group)?;
            let tick = start(tick)?;
            Ok(session
                .as_mut()
                .ok_or_else(invalid)?
                .register(root, id, tick, verb)
                .map_err(|e| e.at(id, id, tick))?
                .to_string())
        }
        _ => Err(invalid()),
    }
}
fn reply(result: &Result<String>) -> String {
    match result {
        Ok(value) => format!("{{\"ok\":{value}}}"),
        Err(e) => {
            let membership = e.membership.as_ref().map_or_else(String::new, |read| {
                let release = read.release_errno.map_or_else(|| "null".into(), |n| n.to_string());
                format!(
                    ",\"membership_read\":{{\"stage\":\"{}\",\"operation\":\"{}\",\"errno\":{},\"read_close_failed\":{},\"release_errno\":{release},\"both_releases_failed\":{}}}",
                    read.stage, read.operation, read.errno, read.read_close_failed, read.both_releases_failed
                )
            });
            let repoll = e
                .descendant_repoll_errno
                .map_or_else(String::new, |n| format!(",\"descendant_repoll_errno\":{n}"));
            let ranked = e.registered_group_read.map_or_else(String::new, |stage| {
                format!(",\"registered_group_read\":{}", stage as u8)
            });
            format!(
                "{{\"error\":{{\"errno\":{},\"operation\":\"{}\",\"phase\":\"{}\",\"pid\":{},\"tid\":{},\"start\":{},\"task_start\":{},\"source\":\"{}\"{membership}{repoll}{ranked}}}}}",
                e.errno, e.op, e.phase, e.pid, e.tid, e.start, e.task_start, e.source
            )
        }
    }
}
fn write_reply(out: &mut impl Write, response: Result<String>) -> Result<()> {
    // A delivered refusal is a protocol response. On a broken channel the earlier fault stays primary.
    writeln!(out, "{}", reply(&response))
        .and_then(|()| out.flush())
        .map_err(|error| {
            response
                .err()
                .unwrap_or_else(|| Fault::io("protocol", error))
        })
}

fn serve() -> Result<()> {
    if !linux::platform() {
        return Err(invalid());
    }
    let root = Dir::root()?;
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut session = None;
    loop {
        let mut buf = Vec::new();
        let n = input
            .by_ref()
            .take(16385)
            .read_until(b'\n', &mut buf)
            .map_err(|e| Fault::io("protocol", e))?;
        if n == 0 {
            break;
        }
        if n > 16384 || buf.pop() != Some(b'\n') {
            return Err(invalid());
        }
        let line = std::str::from_utf8(&buf).map_err(|_| invalid())?;
        let cmd: Vec<_> = line.split_ascii_whitespace().collect();
        if cmd == ["QUIT"] {
            let closed = linux::checked(
                session.take().map(Session::close).unwrap_or(Ok(())),
                root.close(),
            );
            return write_reply(&mut output, closed.map(|()| "true".to_string()));
        }
        write_reply(&mut output, command(&cmd, &root, &mut session))?;
    }
    linux::checked(
        session.take().map(Session::close).unwrap_or(Ok(())),
        root.close(),
    )
}
fn main() {
    if serve().is_err() {
        let _ = io::stderr().write_all(b"qualification observer: service stopped\n");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Check the actual JSON tree without putting a serialized response in argv.
    pub(super) fn assert_error_detail(
        wire: &str,
        operation: &str,
        errno: i32,
        detail: Option<(&str, i32)>,
    ) {
        use std::process::{Command, Stdio};

        const CHECK: &str = r#"
import json
import sys

def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj

def reject_constant(token):
    raise ValueError("nonfinite JSON value")

try:
    text = sys.stdin.buffer.read().decode("utf-8")
    packet = json.loads(text, object_pairs_hook=unique, parse_constant=reject_constant)
    if type(packet) is not dict or set(packet) != {"error"} or type(packet["error"]) is not dict:
        sys.exit(65)
    fields = {"errno", "operation", "phase", "pid", "tid", "start", "task_start", "source", sys.argv[1]}
    if set(packet["error"]) != fields or packet["error"]["operation"] != sys.argv[3]:
        sys.exit(65)
    primary = packet["error"]["errno"]
    if type(primary) is not int or primary != int(sys.argv[4]):
        sys.exit(65)
    value = packet["error"][sys.argv[1]]
    if type(value) is not int or value != int(sys.argv[2]):
        sys.exit(65)
except (ValueError, RecursionError):
    sys.exit(65)
"#;
        let (field, expected) = detail.unwrap_or(("errno", errno));
        let mut child = Command::new("/usr/bin/python3")
            .args(["-IB", "-c", CHECK, field])
            .arg(expected.to_string())
            .arg(operation)
            .arg(errno.to_string())
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("start the JSON checker");
        let sent = child
            .stdin
            .take()
            .expect("piped input")
            .write_all(wire.as_bytes());
        let status = child.wait();
        sent.expect("send the complete test response");
        let status = status.expect("wait for the JSON checker");
        assert!(
            status.success(),
            "invalid {operation} refusal or error.{field} for {expected}: {status} (primary errno {errno})"
        );
    }

    fn assert_close_refusal(bytes: &[u8]) {
        let wire = std::str::from_utf8(bytes).expect("UTF-8 refusal");
        let (packet, remainder) = wire.split_once('\n').expect("terminated refusal");
        assert!(remainder.is_empty(), "expected one response line");
        assert_error_detail(packet, "close", 4, None);
    }

    #[derive(Default)]
    struct RefusingWriter {
        refuse_write: bool,
        wrote: bool,
        flushed: bool,
        bytes: Vec<u8>,
    }
    impl Write for RefusingWriter {
        fn write(&mut self, data: &[u8]) -> io::Result<usize> {
            self.wrote = true;
            if self.refuse_write {
                return Err(io::Error::from_raw_os_error(32)); // EPIPE on supported Fedora.
            }
            self.bytes.extend_from_slice(data);
            Ok(data.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            self.flushed = true;
            Err(io::Error::from_raw_os_error(28)) // ENOSPC on supported Fedora.
        }
    }

    #[test]
    fn response_preserves_the_transport_errno_or_the_earlier_refusal() {
        for refuse_write in [true, false] {
            for earlier in [false, true] {
                let mut out = RefusingWriter {
                    refuse_write,
                    ..Default::default()
                };
                let primary = Fault::new("close", 4);
                let response = if earlier {
                    Err(primary.clone())
                } else {
                    Ok("true".to_string())
                };
                let error = write_reply(&mut out, response).unwrap_err();
                assert!(out.wrote);
                assert_eq!(out.flushed, !refuse_write);
                if earlier {
                    assert_eq!(error, primary);
                } else {
                    assert_eq!(error.op, "protocol");
                    assert_eq!(error.errno, if refuse_write { 32 } else { 28 });
                }
                if refuse_write {
                    assert!(out.bytes.is_empty());
                } else if earlier {
                    assert_close_refusal(&out.bytes);
                } else {
                    assert_eq!(out.bytes, b"{\"ok\":true}\n");
                }
            }
        }
        let mut delivered = Vec::new();
        write_reply(&mut delivered, Err(Fault::new("close", 4))).unwrap();
        assert_close_refusal(&delivered);
    }
}
