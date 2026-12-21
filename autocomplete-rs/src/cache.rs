//! Completion cache: `~/.autocomplete/cache/acsh-<md5>.txt`, LRU-evicted
//! (port of the bash `list_cache` + eviction loop).

use crate::config::Config;
use std::fs;
use std::path::PathBuf;
use std::time::SystemTime;

pub fn hash(input: &str) -> String {
    format!("{:x}", md5::compute(input.as_bytes()))
}

fn cache_file(cfg: &Config, key: &str) -> PathBuf {
    cfg.cache_dir.join(format!("acsh-{key}.txt"))
}

/// Read a cached completion, refreshing its mtime (like `touch` in the
/// original). Returns None when the cache is empty/missing or size is 0.
pub fn get(cfg: &Config, key: &str) -> Option<String> {
    if cfg.cache_size == 0 {
        return None;
    }
    let path = cache_file(cfg, key);
    let text = fs::read_to_string(&path).ok()?;
    if let Ok(f) = fs::File::options().read(true).write(true).open(&path) {
        let _ = f.set_modified(SystemTime::now());
    }
    Some(text)
}

/// Store a completion and evict the least-recently-used entries beyond
/// `cache_size` (port of the `while list_cache | wc -l > cache_size` loop).
pub fn put(cfg: &Config, key: &str, content: &str) {
    if cfg.cache_size == 0 {
        return;
    }
    if fs::create_dir_all(&cfg.cache_dir).is_err() {
        return;
    }
    let _ = fs::write(cache_file(cfg, key), content);
    evict(cfg);
}

fn evict(cfg: &Config) {
    let Ok(rd) = fs::read_dir(&cfg.cache_dir) else {
        return;
    };
    let mut entries: Vec<(SystemTime, PathBuf)> = rd
        .flatten()
        .filter_map(|e| {
            let path = e.path();
            let mtime = e.metadata().and_then(|m| m.modified()).ok()?;
            Some((mtime, path))
        })
        .collect();
    if entries.len() <= cfg.cache_size {
        return;
    }
    entries.sort_by_key(|(t, _)| *t);
    for (_, path) in entries.iter().take(entries.len() - cfg.cache_size) {
        let _ = fs::remove_file(path);
    }
}

/// Number of cached entries (port of `list_cache | wc -l`).
pub fn count(cfg: &Config) -> usize {
    let Ok(rd) = fs::read_dir(&cfg.cache_dir) else {
        return 0;
    };
    rd.flatten()
        .filter(|e| {
            e.file_name()
                .to_string_lossy()
                .starts_with("acsh-")
        })
        .count()
}

/// Remove all cached completions (port of `clear_command`'s cache loop).
pub fn clear(cfg: &Config) -> usize {
    let Ok(rd) = fs::read_dir(&cfg.cache_dir) else {
        return 0;
    };
    let mut removed = 0;
    for e in rd.flatten() {
        if e.file_name().to_string_lossy().starts_with("acsh-") {
            if fs::remove_file(e.path()).is_ok() {
                removed += 1;
            }
        }
    }
    removed
}