// SPDX-License-Identifier: MIT
//! Syntax collector for scripts/dev-tools/review-rust in yt-dlp-aria2-downloader-gui.
//! Read one regular stdin image and return bounded source offsets. Source files,
//! attributes and macro bodies are never compiled or executed.

use proc_macro2::Span;
use std::io::{self, Read, Write};
use std::os::fd::AsFd;
use std::os::unix::fs::MetadataExt;
use std::{env, fs::File, process::ExitCode};
use syn::parse::{ParseStream, Parser};
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{Expr, ForeignItemFn, ImplItemFn, Item, Macro, Signature, TraitItemFn};

const MAX_SOURCE: u64 = 16 * 1024 * 1024;
const MAX_OUTPUT: usize = 32 * 1024 * 1024;
const MAX_RECORDS: usize = 200_000;
const HEADER: &str = "YT-RUST-SYNTAX\t1";
type Refusal = &'static str;

struct Index {
    prefix_bytes: usize,
    size: usize,
    owner: Option<usize>,
    counts: [usize; 4],
    body: String,
    error: Option<Refusal>,
}

impl Index {
    fn new(prefix_bytes: usize, size: usize) -> Self {
        Self {
            prefix_bytes,
            size,
            owner: None,
            counts: [0; 4],
            body: String::new(),
            error: None,
        }
    }

    fn location(&mut self, span: Span) -> String {
        let range = span.byte_range();
        if range.start >= range.end || range.end > self.size - self.prefix_bytes {
            self.error.get_or_insert("unavailable source coordinate");
            return String::new();
        }
        format!(
            "{}:{}",
            self.prefix_bytes + range.start,
            self.prefix_bytes + range.end
        )
    }

    fn optional(&mut self, span: Option<Span>) -> String {
        span.map_or_else(|| "-".to_owned(), |value| self.location(value))
    }

    fn record(&mut self, section: usize, kind: &str, span: Span, extra: &[String]) {
        let at = self.location(span);
        if self.error.is_some() {
            return;
        }
        let owner = self.owner.map_or_else(|| "-".to_owned(), |n| n.to_string());
        let category = ["D", "C", "X", "B"][section];
        let mut line = format!("{category}\t{owner}\t{kind}\t{at}");
        for field in extra {
            line.push('\t');
            line.push_str(field);
        }
        line.push('\n');
        if self.body.len() + line.len() > MAX_OUTPUT
            || self.counts.iter().sum::<usize>() >= MAX_RECORDS
        {
            self.error.get_or_insert("syntax report exceeds its limit");
            return;
        }
        self.body.push_str(&line);
        self.counts[section] += 1;
    }

    /// Keep a lexical owner for nested declarations, callbacks and control flow.
    fn declaration(
        &mut self,
        kind: &str,
        span: Span,
        name: Option<Span>,
        params: Option<Span>,
        visit: impl FnOnce(&mut Self),
    ) {
        let id = self.counts[0];
        let details = [self.optional(name), self.optional(params)];
        self.record(0, kind, span, &details);
        if self.error.is_none() {
            let outer = self.owner.replace(id);
            visit(self);
            self.owner = outer;
        }
    }

    fn function(&mut self, kind: &str, span: Span, sig: &Signature, visit: impl FnOnce(&mut Self)) {
        self.declaration(
            kind,
            span,
            Some(sig.ident.span()),
            Some(sig.paren_token.span.join()),
            visit,
        );
    }

    fn foreign_function(&mut self, span: Span, node: &ForeignItemFn) {
        self.function("ForeignFunction", span, &node.sig, |s| {
            s.record(3, "ExternalImplementation", node.sig.ident.span(), &[]);
            visit::visit_foreign_item_fn(s, node);
        });
    }

    fn call<'a>(
        &mut self,
        kind: &str,
        span: Span,
        callee: Span,
        receiver: Option<Span>,
        args: impl Iterator<Item = &'a Expr>,
    ) {
        let mut positions = String::new();
        for arg in args {
            if !positions.is_empty() {
                positions.push(',');
            }
            positions.push_str(&self.location(arg.span()));
            if self.error.is_some() || positions.len() > MAX_OUTPUT {
                self.error
                    .get_or_insert("invalid or oversized operand list");
                return;
            }
        }
        let fields = [self.location(callee), self.optional(receiver), positions];
        self.record(1, kind, span, &fields);
    }
}

/// Recover a safe foreign declaration when syn preserves it as raw tokens.
/// Parse the full item using the original spans, without expanding attributes.
fn safe_foreign_fn(input: ParseStream<'_>) -> syn::Result<ForeignItemFn> {
    let attrs = input.call(syn::Attribute::parse_outer)?;
    let vis = input.parse()?;
    let modifier: syn::Ident = input.parse()?;
    if modifier != "safe" || !input.peek(syn::Token![fn]) {
        return Err(input.error("expected a safe foreign function"));
    }
    Ok(ForeignItemFn {
        attrs,
        vis,
        sig: input.parse()?,
        semi_token: input.parse()?,
    })
}

impl<'ast> Visit<'ast> for Index {
    fn visit_item(&mut self, node: &'ast Item) {
        match node {
            Item::Fn(f) => {
                self.function("Function", f.span(), &f.sig, |s| visit::visit_item_fn(s, f))
            }
            Item::Trait(t) => {
                self.declaration("Trait", t.span(), Some(t.ident.span()), None, |s| {
                    visit::visit_item_trait(s, t)
                })
            }
            Item::Impl(i) => {
                self.declaration("Impl", i.span(), Some(i.self_ty.span()), None, |s| {
                    visit::visit_item_impl(s, i)
                })
            }
            Item::Mod(m) if m.content.is_some() => {
                self.declaration("Module", m.span(), Some(m.ident.span()), None, |s| {
                    visit::visit_item_mod(s, m)
                })
            }
            Item::Mod(m) => {
                self.record(3, "ExternalModule", m.span(), &[]);
                visit::visit_item_mod(self, m);
            }
            Item::Use(u) => {
                self.record(3, "Use", u.span(), &[]);
                visit::visit_item_use(self, u);
            }
            Item::ExternCrate(e) => {
                self.record(3, "ExternCrate", e.span(), &[]);
                visit::visit_item_extern_crate(self, e);
            }
            Item::Verbatim(_) => self.record(3, "Verbatim", node.span(), &[]),
            Item::Macro(m) if m.mac.path.is_ident("macro_rules") && m.ident.is_some() => {
                self.declaration(
                    "MacroDefinition",
                    m.span(),
                    m.ident.as_ref().map(Spanned::span),
                    None,
                    |s| {
                        s.record(3, "UnexpandedMacro", m.mac.span(), &[]);
                        for attr in &m.attrs {
                            s.visit_attribute(attr);
                        }
                    },
                );
            }
            _ => visit::visit_item(self, node),
        }
    }

    fn visit_impl_item(&mut self, node: &'ast syn::ImplItem) {
        if let syn::ImplItem::Verbatim(_) = node {
            self.record(3, "Verbatim", node.span(), &[]);
        } else {
            visit::visit_impl_item(self, node);
        }
    }

    fn visit_impl_item_fn(&mut self, node: &'ast ImplItemFn) {
        self.function("Method", node.span(), &node.sig, |s| {
            visit::visit_impl_item_fn(s, node)
        });
    }

    fn visit_trait_item(&mut self, node: &'ast syn::TraitItem) {
        if let syn::TraitItem::Verbatim(_) = node {
            self.record(3, "Verbatim", node.span(), &[]);
        } else {
            visit::visit_trait_item(self, node);
        }
    }

    fn visit_trait_item_fn(&mut self, node: &'ast TraitItemFn) {
        self.function("TraitMethod", node.span(), &node.sig, |s| {
            visit::visit_trait_item_fn(s, node)
        });
    }

    fn visit_foreign_item(&mut self, node: &'ast syn::ForeignItem) {
        let syn::ForeignItem::Verbatim(tokens) = node else {
            return visit::visit_foreign_item(self, node);
        };
        if let Ok(function) = safe_foreign_fn.parse2(tokens.clone()) {
            self.foreign_function(node.span(), &function);
        } else {
            self.record(3, "Verbatim", node.span(), &[]);
        }
    }

    fn visit_foreign_item_fn(&mut self, node: &'ast ForeignItemFn) {
        self.foreign_function(node.span(), node);
    }

    fn visit_attribute(&mut self, attr: &'ast syn::Attribute) {
        self.record(3, "Attribute", attr.span(), &[]);
    }

    fn visit_macro(&mut self, mac: &'ast Macro) {
        self.call(
            "Macro",
            mac.span(),
            mac.path.span(),
            None,
            std::iter::empty(),
        );
        self.record(3, "UnexpandedMacro", mac.span(), &[]);
    }

    fn visit_expr(&mut self, node: &'ast Expr) {
        match node {
            Expr::Closure(c) => {
                let Some(params) = c.or1_token.span().join(c.or2_token.span()) else {
                    self.error.get_or_insert("unavailable closure coordinates");
                    return;
                };
                self.declaration("Closure", c.span(), None, Some(params), |s| {
                    visit::visit_expr_closure(s, c)
                });
                return;
            }
            Expr::Async(a) => {
                self.declaration("AsyncBlock", a.span(), None, None, |s| {
                    visit::visit_expr_async(s, a)
                });
                return;
            }
            Expr::Call(c) => self.call("Call", c.span(), c.func.span(), None, c.args.iter()),
            Expr::MethodCall(c) => self.call(
                "MethodCall",
                c.span(),
                c.method.span(),
                Some(c.receiver.span()),
                c.args.iter(),
            ),
            Expr::Return(r) => self.record(2, "Return", r.span(), &[]),
            Expr::Try(t) => self.record(2, "Try", t.span(), &[]),
            Expr::Yield(y) => self.record(2, "Yield", y.span(), &[]),
            Expr::Break(b) => self.record(2, "Break", b.span(), &[]),
            Expr::Continue(c) => self.record(2, "Continue", c.span(), &[]),
            Expr::TryBlock(t) => self.record(3, "TryBlock", t.span(), &[]),
            Expr::Verbatim(_) => self.record(3, "Verbatim", node.span(), &[]),
            _ => {}
        }
        visit::visit_expr(self, node);
    }
}

fn collect(source: &str) -> Result<Index, Refusal> {
    let file = syn::parse_file(source).map_err(|_| "invalid Rust source")?;
    // syn removes the BOM and the shebang (but preserves the newline after it).
    let prefix = usize::from(source.starts_with('\u{feff}')) * '\u{feff}'.len_utf8()
        + file.shebang.as_ref().map_or(0, String::len);
    let mut index = Index::new(prefix, source.len());
    index.visit_file(&file);
    if let Some(error) = index.error {
        return Err(error);
    }
    Ok(index)
}

/// Frame the three compiled inputs so the caller can compare each byte to its checkout.
fn build_inputs(mut out: impl Write) -> io::Result<()> {
    for data in [
        include_bytes!("../Cargo.toml").as_slice(),
        include_bytes!("../Cargo.lock").as_slice(),
        include_bytes!("main.rs").as_slice(),
    ] {
        out.write_all(&(data.len() as u64).to_be_bytes())?;
        out.write_all(data)?;
    }
    out.flush()
}

fn run() -> Result<(), Refusal> {
    let mut args = env::args_os().skip(1);
    let nonce = args
        .next()
        .and_then(|s| s.into_string().ok())
        .ok_or("missing request identity")?;
    if args.next().is_some() {
        return Err("invalid argument count");
    }
    if nonce == "--build-inputs" {
        return build_inputs(io::BufWriter::new(io::stdout().lock()))
            .map_err(|_| "cannot write complete build inputs");
    }
    if nonce.len() != 32
        || !nonce
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("invalid request identity");
    }
    let input = io::stdin();
    let fd = input
        .as_fd()
        .try_clone_to_owned()
        .map_err(|_| "source identity unavailable")?;
    let file = File::from(fd);
    let meta = file.metadata().map_err(|_| "source identity unavailable")?;
    if !meta.is_file() || meta.len() > MAX_SOURCE {
        return Err("invalid source type or size");
    }
    let mut bytes = Vec::new();
    file.take(MAX_SOURCE + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "source read failed")?;
    if u64::try_from(bytes.len()).ok() != Some(meta.len()) {
        return Err("incomplete or oversized source image");
    }
    let source = std::str::from_utf8(&bytes).map_err(|_| "invalid UTF-8 Rust source")?;
    let index = collect(source)?;
    let [ds, cs, xs, bs] = index.counts;
    let mut out = io::BufWriter::new(io::stdout().lock());
    writeln!(
        out,
        "{HEADER}\t{nonce}\t{}\t{}\t{}",
        meta.dev(),
        meta.ino(),
        meta.len()
    )
    .and_then(|()| out.write_all(index.body.as_bytes()))
    .and_then(|()| writeln!(out, "END\t{nonce}\t{ds}\t{cs}\t{xs}\t{bs}"))
    .and_then(|()| out.flush())
    .map_err(|_| "cannot write complete syntax report")
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(reason) => {
            eprintln!("Rust syntax collection failed: {reason}");
            ExitCode::from(65)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_implicit_and_explicit_receivers_separate() {
        let out = collect("fn f(x: A) { x.m(1); f(x); }").unwrap();
        assert_eq!(out.counts, [1, 2, 0, 0]);
        assert!(
            out.body
                .contains("C\t0\tMethodCall\t13:19\t15:16\t13:14\t17:18\n")
        );
        assert!(out.body.contains("C\t0\tCall\t21:25\t21:22\t-\t23:24\n"));
    }

    #[test]
    fn counts_closed_scopes_and_opaque_tokens() {
        let out = collect("fn f() { let c = || { return g()?; }; trace!(hidden()); }").unwrap();
        assert_eq!(out.counts, [2, 2, 2, 1]);
        assert!(out.body.contains("C\t1\tCall\t"));
        assert!(out.body.contains("X\t1\tTry\t"));
        assert!(out.body.contains("B\t0\tUnexpandedMacro\t"));
        assert!(collect("fn broken(").is_err());
    }

    #[test]
    fn keeps_safe_foreign_functions_and_marks_opaque_items() {
        let source = r#"unsafe extern "C" { #[link_name="abs"] pub safe fn magnitude(x:i32)->i32; safe static VERSION:i32; }"#;
        let out = collect(source).unwrap();
        let start = source.find("magnitude").unwrap();
        let name = format!("{start}:{}", start + "magnitude".len());
        assert_eq!(out.counts, [1, 0, 0, 3]);
        assert!(out.body.contains(&format!("\t{name}\t")));
        assert!(
            out.body
                .contains(&format!("B\t0\tExternalImplementation\t{name}\n"))
        );
        assert!(out.body.contains("B\t0\tAttribute\t"));
        assert!(out.body.contains("B\t-\tVerbatim\t"));
    }

    #[test]
    fn preserves_opaque_impl_and_trait_members() {
        let out = collect("impl A { fn absent(); fn live() { ok(); } }").unwrap();
        assert_eq!(out.counts, [2, 1, 0, 1]);
        assert!(out.body.contains("B\t0\tVerbatim\t9:21\n"));
        assert!(out.body.contains("C\t1\tCall\t"));

        // Exercise the visitor independently of which trait syntax syn accepts.
        let source = "fn future();";
        let opaque = syn::TraitItem::Verbatim(source.parse().unwrap());
        let mut index = Index::new(0, source.len());
        index.visit_trait_item(&opaque);
        assert_eq!(index.error, None);
        assert_eq!(index.body, "B\t-\tVerbatim\t0:12\n");
    }

    #[test]
    fn restores_outer_owners_after_nested_closures() {
        let out = collect("fn f(){let c=||{let d=||g();h()};j()}").unwrap();
        assert_eq!(out.counts, [3, 3, 0, 0]);
        let owners: Vec<_> = out
            .body
            .lines()
            .filter_map(|line| line.strip_prefix("C\t"))
            .map(|line| line.split_once('\t').unwrap().0)
            .collect();
        assert_eq!(owners, ["2", "1", "0"]);
    }

    #[test]
    fn uses_exact_utf8_offsets_after_bom_and_shebang() {
        let source = "\u{feff}#!/usr/bin/env rust-script\nfn été(){café();}\n";
        let out = collect(source).unwrap();
        let start = source.find("café").unwrap();
        let callee = format!("{}:{}", start, start + "café".len());
        assert!(out.body.contains(&format!("\t{callee}\t-\t\n")));
        assert_eq!(collect("// empty\n").unwrap().counts, [0; 4]);
    }

    #[test]
    fn keeps_first_error_when_visiting_later_arguments() {
        let expression: Expr = syn::parse_str("g(1)").unwrap();
        let mut index = Index::new(0, 4);
        // Seed the open counter immediately below the real limit.
        index.counts[1] = MAX_RECORDS - 1;
        index.visit_expr(&expression);
        assert!(index.error.is_none());
        index.visit_expr(&expression);
        assert_eq!(index.error, Some("syntax report exceeds its limit"));
        index.visit_expr(&expression);
        assert_eq!(index.error, Some("syntax report exceeds its limit"));
        assert_eq!(index.counts[1], MAX_RECORDS);
    }
}
