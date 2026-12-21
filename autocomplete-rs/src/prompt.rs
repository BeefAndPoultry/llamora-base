//! Prompt construction (port of `_build_prompt` and friends).

use crate::config::Config;
use regex::Regex;
use std::fs;
use std::path::Path;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

pub fn system_message_prompt() -> &'static str {
    "You are a helpful bash_completion script. Generate relevant and concise auto-complete suggestions for the given user command in the context of the current directory, operating system, command history, environment variables, and the command's manual page. The output must be a list of two to five possible completions or rewritten commands, each on a new line, without spanning multiple lines. Each must be a valid command or chain of commands. Do not include backticks or quotes."
}

pub fn output_instructions() -> &'static str {
    "Provide a list of suggested completions or commands that could be run in the terminal. YOU MUST provide a list of two to five possible completions or rewritten commands. DO NOT wrap the commands in backticks or quotes. Each must be a valid command or chain of commands. Focus on the user's intent, recent commands, and the current environment. RETURN A JSON OBJECT WITH THE COMPLETIONS."
}

/// `$USER`, `$PWD`, ... context block (port of `_get_terminal_info`).
///
/// Fields whose variable is unset or empty are omitted entirely (e.g.
/// `$OLDPWD` is usually empty outside interactive shells), so the block
/// carries no `VAR=` noise. The OS line does not use `$OSTYPE`: that is
/// a bash-only variable and typically empty when autocomplete runs
/// non-interactively; the distro name from `/etc/os-release` is used
/// instead.
fn terminal_info_with(get: impl Fn(&str) -> String, os_override: &str) -> String {
    let mut lines: Vec<String> = Vec::new();
    let field = |label: &str, var: &str, lines: &mut Vec<String>| {
        let v = get(var);
        if !v.trim().is_empty() {
            lines.push(format!(" * {label}: ${var}={v}"));
        }
    };
    field("User name", "USER", &mut lines);
    field("Current directory", "PWD", &mut lines);
    field("Previous directory", "OLDPWD", &mut lines);
    field("Home directory", "HOME", &mut lines);
    lines.push(format!(" * Operating system: {}", os_name(os_override)));
    field("Shell", "BASH", &mut lines);
    field("Terminal type", "TERM", &mut lines);
    lines.push(format!(" * Hostname: {}", hostname()));
    lines.join("\n")
}

/// Distro name: the `os_name` config override when set, otherwise from
/// `/etc/os-release` (`PRETTY_NAME`), falling back to `uname -sr`.
/// Never empty.
fn os_name(os_override: &str) -> String {
    let override_name = os_override.trim();
    if !override_name.is_empty() {
        return override_name.to_string();
    }
    if let Ok(text) = fs::read_to_string("/etc/os-release") {
        for line in text.lines() {
            if let Some(rest) = line.strip_prefix("PRETTY_NAME=") {
                let v = rest.trim().trim_matches('"');
                if !v.is_empty() {
                    return v.to_string();
                }
            }
        }
    }
    Command::new("uname")
        .arg("-sr")
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "unknown".into())
}

fn hostname() -> String {
    if let Ok(h) = std::env::var("HOSTNAME") {
        if !h.is_empty() {
            return h;
        }
    }
    fs::read_to_string("/proc/sys/kernel/hostname")
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|_| "unknown".into())
}

/// Environment variable *names* visible to the prompt (port of the
/// `env | grep ...` pipeline: drop `ACSH_*` and the names already covered
/// by the terminal-info block; the original matched substrings, so we do too).
pub fn other_env_var_names() -> String {
    const EXCLUDED: &[&str] = &[
        "PWD", "BASH", "USER", "HOME", "TERM", "OLDPWD", "HOSTNAME",
    ];
    let mut names: Vec<String> = std::env::vars()
        .map(|(k, _)| k)
        .filter(|k| !k.starts_with("ACSH_"))
        .filter(|k| !EXCLUDED.iter().any(|x| k.contains(x)))
        .collect();
    names.sort();
    names.join("\n")
}

/// Last N lines of the shell history file (port of `history | tail`).
pub fn command_history(limit: usize) -> String {
    let path = std::env::var_os("HISTFILE")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| crate::config::home_dir().join(".bash_history"));
    let Ok(text) = fs::read_to_string(&path) else {
        return String::new();
    };
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    let start = lines.len().saturating_sub(limit);
    lines[start..].join("\n")
}

/// Redact long hex runs, UUIDs and API-key-like tokens (port of
/// `_get_clean_command_history`'s three sed passes).
pub fn clean_command_history(history: &str) -> String {
    let hex = Regex::new(r"\b[0-9a-fA-F]{32,40}\b").unwrap();
    let uuid = Regex::new(r"\b[0-9a-fA-F-]{36}\b").unwrap();
    let key = Regex::new(r"\b[A-Za-z0-9]{16,40}\b").unwrap();
    let out = hex.replace_all(history, "REDACTED_HASH");
    let out = uuid.replace_all(&out, "REDACTED_UUID");
    key.replace_all(&out, "REDACTED_APIKEY").into_owned()
}

/// `ls -ld`-style listing of regular files in the current directory,
/// sorted descending like the original `find ... | sort -r | head`.
pub fn recent_files(limit: usize) -> String {
    let Ok(entries) = fs::read_dir(".") else {
        return String::new();
    };
    let mut files: Vec<(SystemTime, String)> = Vec::new();
    for entry in entries.flatten() {
        // find -type f: regular files only (symlinks excluded, like the original).
        // DirEntry::file_type() does not follow symlinks; entry.metadata() does.
        let is_file = entry.file_type().map(|t| t.is_file()).unwrap_or(false);
        if !is_file {
            continue;
        }
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        let name = entry.file_name().to_string_lossy().to_string();
        let mtime = meta.modified().unwrap_or(UNIX_EPOCH);
        files.push((mtime, name));
    }
    // Most recently modified first; names break ties deterministically.
    files.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    files.truncate(limit);
    files
        .into_iter()
        .map(|(_, name)| name)
        .collect::<Vec<_>>()
        .join("\n")
}

/// Manual page for the command, truncated to `cfg.man_page_lines` lines.
/// Returns an empty string when no page exists (the section is then omitted
/// from the prompt entirely — a "no manual page" notice is just noise).
///
/// Uses `man` instead of the old `<cmd> --help` probe: not every program
/// accepts `--help`, and running arbitrary flags on arbitrary binaries can
/// have side effects, while man pages are inert text. For two-word commands
/// (`git checkout`, `systemctl restart`) the subcommand page (`git-checkout`)
/// is tried first, falling back to the parent (`git`).
pub fn man_page(user_input: &str, cfg: &Config) -> String {
    let words: Vec<&str> = user_input.split_whitespace().collect();
    let Some(first) = words.first() else {
        return String::new();
    };
    let mut names = vec![first.to_string()];
    if let Some(second) = words.get(1) {
        names.insert(0, format!("{first}-{second}"));
    }
    for name in &names {
        // MANWIDTH keeps wrapped lines narrow so the line cap is meaningful;
        // piped stdout means man skips the pager. A missing page makes man
        // exit non-zero, which just falls through to the next candidate.
        let Ok(out) = Command::new("man")
            .arg(name)
            .env("MANWIDTH", "80")
            .env("MANPAGER", "cat")
            .output()
        else {
            continue;
        };
        if !out.status.success() {
            continue;
        }
        let text = String::from_utf8_lossy(&out.stdout).to_string();
        let text = take_lines(&text, cfg.man_page_lines);
        if !text.trim().is_empty() {
            return text;
        }
    }
    String::new()
}

/// First `max` lines of `text`, on line boundaries.
fn take_lines(text: &str, max: usize) -> String {
    text.lines().take(max).collect::<Vec<_>>().join("\n")
}

/// The full user prompt (port of `_build_prompt`).
pub fn build_prompt(user_input: &str, cfg: &Config) -> String {
    let history = clean_command_history(&command_history(cfg.max_history_commands));
    let recent = recent_files(cfg.max_recent_files);
    let man = man_page(user_input, cfg);
    format!(
        "User command: `{user_input}`

# Terminal Context
## Environment variables
{terminal}

Other defined environment variables
```
{envs}
```

## History
Recently run commands (some information redacted):
```
{history}
```

{file_system}{manual_page}# Instructions
{instructions}
",
        terminal = terminal_info_with(
            |k| std::env::var(k).unwrap_or_default(),
            &cfg.os_name,
        ),
        envs = other_env_var_names(),
        file_system = file_system_section(&recent),
        manual_page = manual_page_section(&man),
        instructions = output_instructions(),
    )
}

/// The `## File system` block, or nothing at all when the directory has no
/// regular files — an empty code fence is noise.
fn file_system_section(recent: &str) -> String {
    if recent.trim().is_empty() {
        String::new()
    } else {
        format!("## File system\nMost recently modified files:\n```\n{recent}\n```\n\n")
    }
}

/// The `## Manual page` block, or nothing at all when `man` found no page —
/// a "no manual page available" notice is noise, not context.
fn manual_page_section(man: &str) -> String {
    if man.trim().is_empty() {
        String::new()
    } else {
        format!("## Manual page\n{man}\n\n")
    }
}

/// Deterministic machine signature (the original had a `$$USER` typo that
/// mixed in the PID; we hash `uname -a|$USER` as intended).
pub fn machine_signature() -> String {
    let uname = Command::new("uname")
        .arg("-a")
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_default();
    let user = std::env::var("USER").unwrap_or_default();
    format!("{:x}", md5::compute(format!("{uname}|{user}")))
}

pub fn now_unix() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

#[allow(dead_code)]
fn _unused(p: &Path) {
    let _ = p;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_secrets_like_the_original() {
        let input = "export TOKEN=abcdefghij1234567890abcd and sha 0123456789abcdef0123456789abcdef0123 plus 550e8400-e29b-41d4-a716-446655440000 and plain word";
        let out = clean_command_history(input);
        assert!(out.contains("REDACTED_APIKEY"));
        assert!(out.contains("REDACTED_HASH"));
        assert!(out.contains("REDACTED_UUID"));
        assert!(!out.contains("550e8400"));
        assert!(out.contains("plain word"));
    }

    #[test]
    fn terminal_info_skips_empty_fields() {
        let out = terminal_info_with(|k| match k {
            "USER" => "ray".into(),
            "PWD" => "/home/ray".into(),
            "OLDPWD" => String::new(), // unset: must not appear
            "HOME" => "/home/ray".into(),
            "BASH" => String::new(),
            "TERM" => "xterm-256color".into(),
            _ => String::new(),
        }, "");
        assert!(out.contains(" * User name: $USER=ray"));
        assert!(out.contains(" * Current directory: $PWD=/home/ray"));
        assert!(out.contains(" * Operating system: "));
        assert!(!out.contains("OLDPWD"));
        assert!(!out.contains("$BASH="));
        assert!(!out.contains("OSTYPE"));
    }

    #[test]
    fn file_system_section_omitted_when_empty() {
        assert_eq!(file_system_section(""), "");
        assert_eq!(file_system_section("\n  "), "");
        let s = file_system_section("-rw-r--r-- 1 ray ray 0 Dec 21 03:00 x");
        assert!(s.starts_with("## File system\nMost recently modified files:\n"));
        assert!(s.ends_with("```\n\n"));
    }

    #[test]
    fn manual_page_section_omitted_when_empty() {
        assert_eq!(manual_page_section(""), "");
        assert_eq!(manual_page_section("\n  "), "");
        let s = manual_page_section("FOO(1)\n\nNAME\n     foo - do things");
        assert!(s.starts_with("## Manual page\n"));
        assert!(s.ends_with("do things\n\n"));
    }

    #[test]
    fn os_name_is_never_empty() {
        assert!(!os_name("").trim().is_empty());
    }

    #[test]
    fn terminal_info_os_name_override() {
        let text = terminal_info_with(|_k| String::new(), "Fedora KDE");
        assert!(text.contains(" * Operating system: Fedora KDE"));
        // A blank override falls back to detection and still yields a name.
        let detected = terminal_info_with(|_k| String::new(), "   ");
        let line = detected
            .lines()
            .find(|l| l.starts_with(" * Operating system:"))
            .expect("os line present");
        assert_ne!(line.trim_end(), " * Operating system:");
    }

}