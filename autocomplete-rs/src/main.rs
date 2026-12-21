//! autocomplete - LLM-powered command-line completion.
//!
//! Rust port of autocomplete.sh (https://github.com/closedloop-technologies/autocomplete-sh).
//! Run `autocomplete --help` for usage, or see README.md.

use std::io::{self, IsTerminal, Write};

mod cache;
mod config;
mod models;
mod prompt;
mod providers;

use config::Config;

const BANNER: &str = "Autocomplete.sh - LLM Powered Bash Completion";
const REPO: &str = "https://github.com/closedloop-technologies/autocomplete-sh";
const DEFAULT_INPUT: &str =
    "Write two to six most likely commands given the provided information";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Err(e) = run(&args) {
        eprintln!("\x1b[31mError:\x1b[0m {e}");
        std::process::exit(1);
    }
}

fn green(s: &str) -> String {
    format!("\x1b[32m{s}\x1b[0m")
}

fn red(s: &str) -> String {
    format!("\x1b[31m{s}\x1b[0m")
}

fn run(args: &[String]) -> io::Result<()> {
    match args.first().map(String::as_str) {
        None => println!("{BANNER} - Version {} - {REPO}", config::VERSION),
        Some("--shell-bash-hook") => print!("{}", bash_hook()),
        Some("--help") | Some("-h") => show_help(),
        Some("--version") | Some("-V") => println!("{}", config::VERSION),
        Some("command") => cmd_command(&args[1..])?,
        Some("model") => cmd_model(&args[1..])?,
        Some("config") => cmd_config(&args[1..])?,
        Some("install") => cmd_install()?,
        Some("remove") => cmd_remove()?,
        Some("enable") => cmd_enable()?,
        Some("disable") => cmd_disable()?,
        Some("clear") => cmd_clear()?,
        Some("usage") => cmd_usage()?,
        Some("system") => cmd_system()?,
        Some(other) => eprintln!(
            "{} Unknown command {other} - run 'autocomplete --help'",
            red("Autocomplete.sh:")
        ),
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// command
// ---------------------------------------------------------------------------

/// Port of `command_command` + `openai_completion`'s cache/logging flow.
fn cmd_command(args: &[String]) -> io::Result<()> {
    // `--dry-run` may appear anywhere in the arguments (original scans each).
    let mut dry_run = false;
    let words: Vec<String> = args
        .iter()
        .filter(|a| {
            if *a == "--dry-run" {
                dry_run = true;
                false
            } else {
                true
            }
        })
        .cloned()
        .collect();
    let user_input = if words.is_empty() {
        DEFAULT_INPUT.to_string()
    } else {
        words.join(" ")
    };

    let cfg = Config::load();

    if dry_run {
        println!("{}", prompt::build_prompt(&user_input, &cfg));
        return Ok(());
    }

    // Cache keyed on the user input (md5), like the original's acsh-<md5>.txt.
    let key = cache::hash(&user_input);
    if let Some(hit) = cache::get(&cfg, &key) {
        println!("{}", hit.trim_end_matches('\n'));
        return Ok(());
    }

    let result = providers::complete(&cfg, &user_input).map_err(io::Error::other)?;
    cache::put(&cfg, &key, &result.content);
    log_usage(&cfg, &user_input, &result);
    println!("{}", result.content.trim_end_matches('\n'));
    Ok(())
}

/// Append `created,user_input_hash,prompt_tokens,completion_tokens,api_cost`
/// to the log file (port of `log_request`).
fn log_usage(cfg: &Config, user_input: &str, r: &providers::CompletionResult) {
    let created = r.created.unwrap_or_else(prompt::now_unix);
    let hash = cache::hash(user_input);
    let cost = r.prompt_tokens as f64 * cfg.api_prompt_cost
        + r.completion_tokens as f64 * cfg.api_completion_cost;
    if let Some(parent) = cfg.log_file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    use std::io::Write;
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&cfg.log_file)
    {
        let _ = writeln!(
            f,
            "{created},{hash},{},{},{:.6}",
            r.prompt_tokens, r.completion_tokens, cost
        );
    }
}

// ---------------------------------------------------------------------------
// model
// ---------------------------------------------------------------------------

fn cmd_model(args: &[String]) -> io::Result<()> {
    let mut cfg = Config::load();

    let selected: (String, String);
    if args.len() > 2 {
        eprintln!(
            "{} SyntaxError: expected 'autocomplete model <provider> <model>'",
            red("Autocomplete.sh -")
        );
        return Ok(());
    }
    if args.len() == 2 {
        match models::lookup(&args[0], &args[1]) {
            Some(m) => selected = (m.provider.to_string(), m.model.to_string()),
            None => {
                eprintln!(
                    "{} Invalid provider or model name: {} {}",
                    red("Autocomplete.sh -"),
                    args[0],
                    args[1]
                );
                return Ok(());
            }
        }
    } else {
        println!("{}", green("Autocomplete.sh - Model Configuration"));
        println!();
        let labels = models::menu_labels();
        let idx = match interactive_menu(&labels)? {
            Some(i) => i,
            None => {
                println!("Model selection cancelled.");
                return Ok(());
            }
        };
        let label = &labels[idx];
        let (p, m) = label.split_once(":\t").unwrap_or((label.as_str(), ""));
        selected = (p.to_string(), m.to_string());
    }

    let info = match models::lookup(&selected.0, &selected.1) {
        Some(m) => m,
        None => {
            eprintln!("{}", red("Autocomplete.sh - model not found in table."));
            return Ok(());
        }
    };

    cfg.set("provider", info.provider)?;
    cfg.set("model", info.model)?;
    cfg.set("endpoint", info.endpoint)?;
    cfg.set("api_prompt_cost", &format!("{}", info.prompt_cost))?;
    cfg.set("api_completion_cost", &format!("{}", info.completion_cost))?;
    cfg = Config::load();

    // Prompt for an API key when the provider needs one and none is set.
    if !info.provider.eq_ignore_ascii_case("ollama") && cfg.active_api_key().is_empty() {
        let prompt = format!("Enter your {} API Key: ", info.provider);
        print!("{prompt}");
        io::stdout().flush()?;
        let config = rpassword::ConfigBuilder::new()
            .input_reader(io::stdin().lock())
            .build();
        if let Ok(key) = rpassword::read_password_with_config(config) {
            let key = key.trim().to_string();
            if !key.is_empty() {
                cfg.set(&format!("{}_api_key", info.provider), &key)?;
                cfg = Config::load();
            }
        }
    }

    println!();
    println!("Model configuration updated.");
    println!("Provider:\t{}", cfg.provider);
    println!("Model:\t\t{}", cfg.model);
    println!("Temperature:\t{}", cfg.temperature);
    println!(
        "Cost/token:\tprompt: ${}, completion: ${}",
        info.prompt_cost, info.completion_cost
    );
    println!("Endpoint:\t{}", cfg.endpoint());
    let key = cfg.active_api_key();
    if key.is_empty() {
        if info.provider.eq_ignore_ascii_case("ollama") {
            println!("API Key:\tNot Used");
        } else {
            println!("API Key:\t{}", red("UNSET"));
            println!(
                "To set it: autocomplete config set {}_api_key <your-api-key>",
                info.provider
            );
        }
    } else {
        println!("API Key:\t{}", mask_key(key));
    }
    println!("To change temperature: autocomplete config set temperature <value>");
    Ok(())
}

fn mask_key(key: &str) -> String {
    let chars: Vec<char> = key.chars().collect();
    if chars.len() > 8 {
        format!(
            "{}...{}",
            chars.iter().take(4).collect::<String>(),
            chars[chars.len() - 4..].iter().collect::<String>()
        )
    } else {
        "****".into()
    }
}

/// Arrow-key selection menu (raw mode). Falls back to a numbered list when
/// stdin is not a terminal. Returns the chosen index, or None on cancel.
fn interactive_menu(labels: &[String]) -> io::Result<Option<usize>> {
    if labels.is_empty() {
        return Ok(None);
    }
    if !io::stdin().is_terminal() {
        for (i, l) in labels.iter().enumerate() {
            println!("{:>3}. {}", i + 1, l.replace('\t', " - "));
        }
        print!("Select a model (1-{}): ", labels.len());
        io::stdout().flush()?;
        let mut line = String::new();
        io::stdin().read_line(&mut line)?;
        let trimmed = line.trim();
        // EOF (empty line) or 'q' cancels, like the interactive menu.
        if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("q") {
            return Ok(None);
        }
        let n: usize = trimmed
            .parse()
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid selection"))?;
        if n == 0 || n > labels.len() {
            return Ok(None);
        }
        return Ok(Some(n - 1));
    }

    use crossterm::cursor::{MoveToColumn, MoveUp};
    use crossterm::event::{self, Event, KeyCode, KeyEvent};
    use crossterm::terminal::{Clear, ClearType, disable_raw_mode, enable_raw_mode};
    use crossterm::execute;

    let mut selected: usize = 0;
    let mut drawn: u16 = 0;
    enable_raw_mode()?;
    let result = loop {
        let mut stdout = io::stdout();
        // Redraw: move back over the previous render and clear it.
        if drawn > 0 {
            execute!(
                stdout,
                MoveUp(drawn),
                MoveToColumn(0),
                Clear(ClearType::FromCursorDown)
            )?;
        }
        for (i, l) in labels.iter().enumerate() {
            let marker = if i == selected { "> " } else { "  " };
            let mut line = String::from(marker);
            for c in l.chars() {
                if c == '\t' {
                    line.push_str(" - ");
                } else {
                    line.push(c);
                }
            }
            line.push('\n');
            write!(stdout, "{line}")?;
        }
        drawn = labels.len() as u16;
        stdout.flush()?;

        match event::read()? {
            Event::Key(KeyEvent {
                code: KeyCode::Up, ..
            }) => {
                selected = (selected + labels.len() - 1) % labels.len();
            }
            Event::Key(KeyEvent {
                code: KeyCode::Down, ..
            }) => {
                selected = (selected + 1) % labels.len();
            }
            Event::Key(KeyEvent {
                code: KeyCode::Enter, ..
            }) => break Some(selected),
            Event::Key(KeyEvent {
                code: KeyCode::Esc | KeyCode::Char('q'),
                ..
            }) => break None,
            _ => {}
        }
    };
    disable_raw_mode()?;
    execute!(
        io::stdout(),
        MoveUp(drawn),
        MoveToColumn(0),
        Clear(ClearType::FromCursorDown)
    )?;
    Ok(result)
}

// ---------------------------------------------------------------------------
// config
// ---------------------------------------------------------------------------

fn cmd_config(args: &[String]) -> io::Result<()> {
    match args.first().map(String::as_str) {
        None => show_config(),
        Some("set") => {
            if args.len() < 3 {
                eprintln!(
                    "{} SyntaxError: expected 'autocomplete config set <key> <value>'",
                    red("Autocomplete.sh -")
                );
                return Ok(());
            }
            let mut cfg = Config::load();
            println!("Setting configuration key '{}' to '{}'", args[1], args[2]);
            cfg.set(&args[1], &args[2])?;
            println!("Configuration updated. Run 'autocomplete config' to review changes.");
            Ok(())
        }
        Some("reset") => {
            println!("Resetting configuration to default values.");
            Config::load().reset()?;
            println!("Configuration reset to defaults.");
            Ok(())
        }
        Some(other) => {
            eprintln!(
                "{} SyntaxError: unknown config subcommand '{other}'",
                red("Autocomplete.sh -")
            );
            Ok(())
        }
    }
}

/// Port of `show_config`: STATUS line, config table, then masked API keys.
fn show_config() -> io::Result<()> {
    println!(
        "{} - Configuration and Settings - Version {}",
        green(BANNER),
        config::VERSION
    );
    if is_disabled() {
        println!(
            "  STATUS: {} - Run 'autocomplete enable' to enable.",
            red("Disabled")
        );
    } else {
        println!("  STATUS: {}", green("Enabled"));
    }
    let path = config::config_path();
    if !path.exists() {
        eprintln!(
            "{} Configuration file not found: {}. Run autocomplete install.",
            red("Autocomplete.sh -"),
            path.display()
        );
        return Ok(());
    }
    let cfg = Config::load();
    for (k, v) in &cfg.raw {
        if k.ends_with("_api_key") {
            continue;
        }
        println!("  {k}: {v}");
    }
    println!("  ====================================================================");
    for (k, v) in &cfg.raw {
        if !k.ends_with("_api_key") {
            continue;
        }
        if v.is_empty() {
            println!("  {k}: {}", red("UNSET"));
        } else {
            println!("  {k}: {}", green(&mask_key(v)));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// usage / system
// ---------------------------------------------------------------------------

/// Port of `usage_command`.
fn cmd_usage() -> io::Result<()> {
    let cfg = Config::load();
    println!("{}", green("Autocomplete.sh - Usage Information"));
    println!();
    println!("Log file: {}", cfg.log_file.display());
    println!();
    let mut total = 0f64;
    let mut count = 0usize;
    if let Ok(text) = std::fs::read_to_string(&cfg.log_file) {
        for line in text.lines() {
            if let Some(cost) = line.rsplit(',').next().and_then(|c| c.trim().parse::<f64>().ok())
            {
                total += cost;
                count += 1;
            }
        }
    }
    let avg = if count > 0 { total / count as f64 } else { 0.0 };
    println!("\tUsage count:\t{count}");
    println!("\tAvg Cost:\t${avg:.4}");
    println!("\tTotal Cost:\t{}", red(&format!("${total:.4}")));
    println!();
    println!(
        "Cache Size: {} of {} in {}",
        cache::count(&cfg),
        cfg.cache_size,
        cfg.cache_dir.display()
    );
    println!("To clear log and cache, run: autocomplete clear");
    Ok(())
}

/// Port of `system_command` (minus the bash-only version lines).
fn cmd_system() -> io::Result<()> {
    println!("{}", green("# System Information"));
    println!();
    if let Ok(out) = std::process::Command::new("uname").arg("-a").output() {
        print!("{}", String::from_utf8_lossy(&out.stdout));
    }
    println!();
    println!("SIGNATURE: {}", prompt::machine_signature());
    println!();
    println!("{}", green("## Terminal Information"));
    println!("{}", terminal_info());
    Ok(())
}

fn terminal_info() -> String {
    let mut info = Vec::new();
    for var in ["TERM", "TERM_PROGRAM", "COLORTERM"] {
        if let Ok(v) = std::env::var(var) {
            info.push(format!("{var}={v}"));
        }
    }
    if info.is_empty() {
        "No terminal information available.".into()
    } else {
        info.join("\n")
    }
}

// ---------------------------------------------------------------------------
// install / remove / enable / disable / clear
// ---------------------------------------------------------------------------

fn cmd_install() -> io::Result<()> {
    let path = Config::build_default_file()?;
    println!("Created configuration file: {}", path.display());
    let cfg = Config::load();
    std::fs::create_dir_all(&cfg.cache_dir)?;

    // Make the binary available as `autocomplete` on PATH.
    let src = std::env::current_exe()?;
    let bin_dir = config::home_dir().join(".local/bin");
    std::fs::create_dir_all(&bin_dir)?;
    let dst = bin_dir.join("autocomplete");
    if src.canonicalize()? != dst.canonicalize().unwrap_or_default() {
        std::fs::copy(&src, &dst)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&dst, std::fs::Permissions::from_mode(0o755))?;
        }
    }

    // Register the completion hook in .bashrc.
    let bashrc = config::home_dir().join(".bashrc");
    let marker = "# Autocomplete.sh (rust)";
    let existing = std::fs::read_to_string(&bashrc).unwrap_or_default();
    if existing.contains(marker) {
        println!("Autocomplete.sh setup already exists in {}", bashrc.display());
    } else {
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&bashrc)?;
        writeln!(
            f,
            "\n{marker}\nif command -v autocomplete &>/dev/null; then\n    eval \"$(autocomplete --shell-bash-hook)\"\nfi"
        )?;
        println!("Added autocomplete.sh setup to {}", bashrc.display());
    }

    println!();
    println!(
        "{}",
        green(&format!(
            "Autocomplete.sh - Version {} installation complete.",
            config::VERSION
        ))
    );
    println!("Run: source {} to enable autocomplete.", bashrc.display());
    println!("Then run: autocomplete model to select a language model.");
    Ok(())
}

fn cmd_remove() -> io::Result<()> {
    // Remove the .bashrc block.
    let bashrc = config::home_dir().join(".bashrc");
    let marker = "# Autocomplete.sh (rust)";
    if let Ok(text) = std::fs::read_to_string(&bashrc) {
        let mut out = String::new();
        let mut skipping = false;
        for line in text.lines() {
            if line.trim() == marker {
                skipping = true;
                continue;
            }
            if skipping {
                // Skip the block's continuation lines (until a blank line).
                if line.trim().is_empty() {
                    skipping = false;
                }
                continue;
            }
            out.push_str(line);
            out.push('\n');
        }
        std::fs::write(&bashrc, out)?;
        println!("Removed autocomplete.sh setup from {}", bashrc.display());
    }
    // Remove the installed binary.
    let dst = config::home_dir().join(".local/bin/autocomplete");
    if dst.exists() {
        std::fs::remove_file(&dst).ok();
        println!("Removed: {}", dst.display());
    }
    // Remove state directory.
    let dir = config::home_dir().join(".autocomplete");
    if dir.exists() {
        std::fs::remove_dir_all(&dir).ok();
        println!("Removed: {}", dir.display());
    }
    println!("Autocomplete.sh removed. Restart your shell to complete removal.");
    Ok(())
}

fn flag_path() -> std::path::PathBuf {
    config::home_dir().join(".autocomplete/disabled")
}

fn is_disabled() -> bool {
    flag_path().exists()
}

fn cmd_enable() -> io::Result<()> {
    if !is_disabled() {
        println!("Autocomplete.sh is already enabled.");
        return Ok(());
    }
    std::fs::remove_file(flag_path())?;
    println!("Autocomplete.sh has been enabled. Press TAB twice for suggestions.");
    Ok(())
}

fn cmd_disable() -> io::Result<()> {
    if is_disabled() {
        println!("Autocomplete.sh is already disabled.");
        return Ok(());
    }
    if let Some(parent) = flag_path().parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(flag_path(), "1")?;
    println!(
        "Autocomplete.sh has been disabled. Re-enable with: autocomplete enable"
    );
    Ok(())
}

/// Port of `clear_command`.
fn cmd_clear() -> io::Result<()> {
    let cfg = Config::load();
    println!("This will clear the cache and log file.");
    println!("Cache directory: {}", red(&cfg.cache_dir.display().to_string()));
    println!("Log file: {}", red(&cfg.log_file.display().to_string()));
    print!("Are you sure? (y/n): ");
    io::stdout().flush()?;
    let mut confirm = String::new();
    io::stdin().read_line(&mut confirm)?;
    if confirm.trim() != "y" {
        println!("Aborted.");
        return Ok(());
    }
    let removed = cache::clear(&cfg);
    if removed > 0 {
        println!("Cleared {removed} cache entries in: {}", cfg.cache_dir.display());
    } else {
        println!("Cache is empty.");
    }
    if cfg.log_file.exists() {
        std::fs::remove_file(&cfg.log_file)?;
        println!("Removed: {}", cfg.log_file.display());
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// help / bash hook
// ---------------------------------------------------------------------------

fn show_help() {
    println!("{}", green(BANNER));
    println!("Usage: autocomplete [options] command");
    println!(
        "       autocomplete [options] install|remove|config|model|enable|disable|clear|usage|system|command|--help"
    );
    println!();
    println!("Autocomplete.sh enhances bash completion with LLM capabilities.");
    println!("Press Tab twice for suggestions.");
    println!("Commands:");
    println!("  command             Run autocomplete (simulate double Tab)");
    println!("  command --dry-run   Show prompt without executing");
    println!("  model               Change language model");
    println!("  model <provider> <model>  Set the model directly");
    println!("  usage               Display usage stats");
    println!("  system              Display system information");
    println!("  config              Show or set configuration values");
    println!("    config set <key> <value>  Set a config value");
    println!("    config reset             Reset config to defaults");
    println!("  install             Install autocomplete to .bashrc");
    println!("  remove              Remove installation from .bashrc");
    println!("  enable              Enable autocomplete");
    println!("  disable             Disable autocomplete");
    println!("  clear               Clear cache and log files");
    println!("  --help              Show this help message");
    println!();
    println!("Submit issues at: {REPO}/issues");
}

/// The bash completion hook, sourced from ~/.bashrc via
/// `eval "$(autocomplete --shell-bash-hook)"`.
fn bash_hook() -> String {
    r#"_autocomplete() {
    local cur line cmd completions
    COMPREPLY=()
    # COMP_CWORD is -1 on an empty line; guard the array subscript.
    cur=""
    [[ ${COMP_CWORD:-} =~ ^[0-9]+$ ]] && cur="${COMP_WORDS[$COMP_CWORD]}"
    # Default to file completion.
    if [[ -n "$cur" ]]; then
        mapfile -t COMPREPLY < <(compgen -f -- "$cur")
    else
        mapfile -t COMPREPLY < <(compgen -f -- "")
    fi
    # Single TAB keeps file completion. Double TAB asks the LLM — unless
    # file completion already narrowed down a non-empty word (an empty word
    # would just list the whole directory, so the LLM is more useful there).
    if [[ ${COMP_TYPE} -ne 63 ]]; then
        return 0
    fi
    if [[ -n "$cur" && ${#COMPREPLY[@]} -gt 0 ]]; then
        return 0
    fi
    # Respect 'autocomplete disable'.
    if [[ -f "$HOME/.autocomplete/disabled" ]]; then
        return 0
    fi
    line="${COMP_LINE}"
    cmd="${COMP_WORDS[0]}"
    completions="$(autocomplete command "$line" 2>/dev/null)"
    [[ -z "$completions" ]] && return 0
    COMPREPLY=()
    # Strip the already-typed command name so the accepted entry doesn't
    # duplicate it; no "1. " numbering (it would be inserted verbatim). Colons
    # are deliberately left as-is: escaping them with sed 's/:/\\:/g' bakes a
    # stray backslash into the accepted entry and the displayed list.
    mapfile -t COMPREPLY < <(printf '%s\n' "$completions" | sed "s/${cmd}[[:space:]]*//")
    [[ ${#COMPREPLY[@]} -eq 0 ]] && COMPREPLY=("$cur")
    return 0
}

_autocomplete_cli() {
    local current=""
    if [[ -n "$COMP_CWORD" && "$COMP_CWORD" -lt "${#COMP_WORDS[@]}" ]]; then
        current="${COMP_WORDS[COMP_CWORD]}"
    fi
    case "$current" in
        config) COMPREPLY=(set reset); return ;;
        command) COMPREPLY=("command --dry-run"); return ;;
    esac
    if [[ -z "$current" ]]; then
        COMPREPLY=(install remove config enable disable clear usage system command model --help)
    fi
}

complete -D -E -F _autocomplete -o nospace
complete -F _autocomplete_cli autocomplete
"#
    .to_string()
}