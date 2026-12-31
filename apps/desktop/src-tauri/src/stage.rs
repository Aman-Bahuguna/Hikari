//! Stage window: transparent, always-on-top, on all Spaces, per-pixel click-through.
//!
//! Click-through strategy (same family as BongoCat / WindowPet): while a window
//! ignores cursor events the webview receives no mouse events at all, so the
//! frontend can't hit-test by itself. A Rust thread polls the *global* cursor
//! position (30 Hz near her / 8 Hz otherwise, only emitting on change) and sends it to the stage in window
//! coordinates; the frontend hit-tests against the avatar's alpha / hit areas and
//! calls `set_click_through` only when the answer flips.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager, Runtime, WebviewWindow};

pub const STAGE: &str = "stage";

pub struct StageState {
    /// Current ignore-cursor-events value, to avoid redundant AppKit calls.
    pub ignoring: AtomicBool,
    /// User lock from the tray: "always click-through" (she can't be grabbed).
    pub locked: AtomicBool,
    /// Stage shown (tray "Hide Hikari" clears it): pauses cursor polling.
    pub visible: AtomicBool,
}

impl Default for StageState {
    fn default() -> Self {
        Self {
            ignoring: AtomicBool::new(false),
            locked: AtomicBool::new(false),
            visible: AtomicBool::new(true),
        }
    }
}

#[derive(Clone, Serialize)]
struct CursorEvent {
    /// Cursor in stage-window logical px (may be outside the window).
    x: f64,
    y: f64,
    inside: bool,
    /// Cursor in global logical px, for eye-follow across the whole screen.
    gx: f64,
    gy: f64,
}

#[tauri::command]
pub fn set_click_through<R: Runtime>(
    window: WebviewWindow<R>,
    state: tauri::State<'_, Arc<StageState>>,
    ignore: bool,
) -> Result<(), String> {
    let ignore = ignore || state.locked.load(Ordering::Relaxed);
    if state.ignoring.swap(ignore, Ordering::Relaxed) != ignore {
        window
            .set_ignore_cursor_events(ignore)
            .map_err(|e| e.to_string())?;
        log::debug!(
            "stage click-through: {}",
            if ignore {
                "on (clicks pass through)"
            } else {
                "off (Hikari takes clicks)"
            }
        );
    }
    Ok(())
}

pub fn set_locked<R: Runtime>(app: &AppHandle<R>, locked: bool) {
    let state = app.state::<Arc<StageState>>();
    state.locked.store(locked, Ordering::Relaxed);
    if let Some(w) = app.get_webview_window(STAGE) {
        let _ = w.set_ignore_cursor_events(locked);
        state.ignoring.store(locked, Ordering::Relaxed);
    }
}

#[cfg(target_os = "macos")]
tauri_nspanel::tauri_panel! {
    panel!(StagePanel {
        config: {
            // Key only when needed (e.g. a future text field), never main:
            // clicking/dragging her must not steal focus from the user's app.
            can_become_key_window: true,
            can_become_main_window: false,
            is_floating_panel: true
        }
    })
}

/// Convert the stage into a non-activating NSPanel that floats over every
/// Space, including other apps' fullscreen Spaces (plain NSWindow + setLevel
/// does neither reliably and activates Hikari on click).
#[cfg(target_os = "macos")]
fn macos_float(window: &WebviewWindow) -> tauri::Result<()> {
    use tauri_nspanel::{CollectionBehavior, PanelLevel, StyleMask, WebviewWindowExt};
    let panel = window
        .to_panel::<StagePanel>()
        .map_err(|e| tauri::Error::Anyhow(anyhow::anyhow!("to_panel: {e:?}")))?;
    if let Err(e) =
        panel.set_style_mask(StyleMask::empty().borderless().nonactivating_panel().into())
    {
        log::warn!("stage style mask: {e:?}");
    }
    panel.set_collection_behavior(
        CollectionBehavior::new()
            .can_join_all_spaces()
            .full_screen_auxiliary()
            .stationary()
            .ignores_cycle()
            .into(),
    );
    // Floating (4) sits above normal app windows but below the menu bar and
    // system UI; with FullScreenAuxiliary it also shows over fullscreen apps.
    panel.set_level(PanelLevel::Floating.value());
    panel.set_floating_panel(true);
    panel.set_hides_on_deactivate(false);
    panel.set_becomes_key_only_if_needed(true);
    panel.set_has_shadow(false);
    panel.order_front_regardless();
    Ok(())
}

/// Default parking point in logical coordinates, constrained to the monitor work area.
/// The native window manager owns actual dragging; this function only guards startup parking.
fn parked_origin(ax: f64, ay: f64, aw: f64, ah: f64, ww: f64, wh: f64) -> (f64, f64) {
    let max_x = (ax + aw - ww).max(ax);
    let max_y = (ay + ah - wh).max(ay);
    (
        (ax + aw - ww - 24.0).clamp(ax, max_x),
        (ay + ah - wh).clamp(ay, max_y),
    )
}

#[derive(Clone, Copy, Deserialize, Serialize)]
struct SavedStagePosition {
    x: f64,
    y: f64,
}

fn stage_position_file<R: Runtime>(app: &AppHandle<R>) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map(|dir| dir.join("stage-position.json"))
        .map_err(|error| error.to_string())
}

/// A rectangle in global logical points: a monitor's work area, or the stage itself.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Area {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}

impl Area {
    fn of(monitor: &tauri::Monitor) -> Self {
        let scale = monitor.scale_factor();
        let area = monitor.work_area();
        Self {
            x: area.position.x as f64 / scale,
            y: area.position.y as f64 / scale,
            w: area.size.width as f64 / scale,
            h: area.size.height as f64 / scale,
        }
    }

    fn overlap(&self, other: &Self) -> f64 {
        let w = (self.x + self.w).min(other.x + other.w) - self.x.max(other.x);
        let h = (self.y + self.h).min(other.y + other.h) - self.y.max(other.y);
        w.max(0.0) * h.max(0.0)
    }
}

/// The work area that shows most of the stage. The top-left corner alone would pick the wrong monitor (or none)
/// when she was dragged a little over an edge or under the menu bar.
fn best_area(stage: Area, areas: &[Area]) -> Option<Area> {
    areas
        .iter()
        .copied()
        .filter(|area| area.overlap(&stage) > 0.0)
        .max_by(|a, b| a.overlap(&stage).total_cmp(&b.overlap(&stage)))
}

fn clamped_origin(stage: Area, area: Area) -> (f64, f64) {
    let max_x = (area.x + area.w - stage.w).max(area.x);
    let max_y = (area.y + area.h - stage.h).max(area.y);
    (stage.x.clamp(area.x, max_x), stage.y.clamp(area.y, max_y))
}

/// Restore the saved logical position on its original monitor where possible.
fn restore_position<R: Runtime>(app: &AppHandle<R>, window: &WebviewWindow<R>) -> bool {
    let Ok(path) = stage_position_file(app) else {
        return false;
    };
    let Ok(raw) = std::fs::read_to_string(path) else {
        return false;
    };
    let Ok(saved) = serde_json::from_str::<SavedStagePosition>(&raw) else {
        return false;
    };
    if !saved.x.is_finite() || !saved.y.is_finite() {
        return false;
    }
    let (Ok(monitors), Ok(size), Ok(scale)) = (
        window.available_monitors(),
        window.outer_size(),
        window.scale_factor(),
    ) else {
        return false;
    };
    let size = size.to_logical::<f64>(scale);
    let stage = Area {
        x: saved.x,
        y: saved.y,
        w: size.width,
        h: size.height,
    };
    let areas: Vec<Area> = monitors.iter().map(Area::of).collect();
    let Some(area) = best_area(stage, &areas).or_else(|| {
        let primary = window.primary_monitor().ok().flatten();
        primary.as_ref().map(Area::of)
    }) else {
        return false;
    };
    let (x, y) = clamped_origin(stage, area);
    window
        .set_position(tauri::LogicalPosition::new(x, y))
        .is_ok()
}

fn save_position<R: Runtime>(app: &AppHandle<R>, window: &WebviewWindow<R>) {
    let (Ok(path), Ok(position), Ok(scale)) = (
        stage_position_file(app),
        window.outer_position(),
        window.scale_factor(),
    ) else {
        return;
    };
    let saved = SavedStagePosition {
        x: position.x as f64 / scale,
        y: position.y as f64 / scale,
    };
    if let Err(error) = write_position(&path, saved) {
        log::warn!("could not save the stage position: {error}");
    }
}

/// Replaces the file atomically, so an interrupted write cannot destroy the last position.
fn write_position(path: &Path, saved: SavedStagePosition) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, serde_json::to_vec(&saved)?)?;
    std::fs::rename(&tmp, path).inspect_err(|_| {
        let _ = std::fs::remove_file(&tmp);
    })
}

/// A drag sends a move event for every frame. Wait until the stage has been still for a moment, then write once,
/// away from the main thread, so saving never makes a drag stutter.
fn save_position_when_still<R: Runtime>(app: AppHandle<R>, window: WebviewWindow<R>) {
    const STILL: Duration = Duration::from_millis(300);
    let (moved, moves) = std::sync::mpsc::channel::<()>();
    let stage = window.clone();
    window.on_window_event(move |event| {
        if matches!(event, tauri::WindowEvent::Moved(_)) {
            let _ = moved.send(());
        }
    });
    std::thread::spawn(move || {
        while moves.recv().is_ok() {
            while moves.recv_timeout(STILL).is_ok() {}
            save_position(&app, &stage);
        }
    });
}

/// Park the stage bottom-right of the primary display, above the Dock.
///
/// Works in **logical points**: with mixed-DPI displays (e.g. a 2x Retina plus
/// a 1x external monitor) physical coordinates are converted with whichever
/// screen's scale the window is on, which put her completely off-screen.
pub fn park<R: Runtime>(window: &WebviewWindow<R>) -> tauri::Result<()> {
    let Some(mon) = window.primary_monitor()? else {
        return Ok(());
    };
    let mscale = mon.scale_factor();
    let area = mon.work_area();
    let (ax, ay) = (
        area.position.x as f64 / mscale,
        area.position.y as f64 / mscale,
    );
    let (aw, ah) = (
        area.size.width as f64 / mscale,
        area.size.height as f64 / mscale,
    );
    let size = window
        .outer_size()?
        .to_logical::<f64>(window.scale_factor()?);
    let (x, y) = parked_origin(ax, ay, aw, ah, size.width, size.height);
    window.set_position(tauri::LogicalPosition::new(x, y))
}

pub fn setup(app: &AppHandle) -> tauri::Result<()> {
    let window = app
        .get_webview_window(STAGE)
        .expect("stage window declared in tauri.conf.json");

    if !restore_position(app, &window) {
        park(&window)?;
    }

    save_position_when_still(app.clone(), window.clone());

    #[cfg(target_os = "macos")]
    macos_float(&window)?;

    // Start click-through; the first cursor event over her flips it off.
    window.set_ignore_cursor_events(true)?;
    app.state::<Arc<StageState>>()
        .ignoring
        .store(true, Ordering::Relaxed);

    spawn_cursor_poll(window, app.state::<Arc<StageState>>().inner().clone());
    Ok(())
}

/// Stage geometry in global logical points, cached from window events so the
/// poll thread never makes a main-thread round trip (each Tauri window getter
/// is a synchronous hop to the event loop — polling four of them at 30 Hz cost
/// ~5 % CPU while idle).
#[derive(Clone, Copy, Default)]
struct Geometry {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}

fn read_geometry<R: Runtime>(w: &WebviewWindow<R>) -> Option<Geometry> {
    let scale = w.scale_factor().ok()?;
    let pos = w.outer_position().ok()?;
    let size = w.outer_size().ok()?;
    Some(Geometry {
        x: pos.x as f64 / scale,
        y: pos.y as f64 / scale,
        w: size.width as f64 / scale,
        h: size.height as f64 / scale,
    })
}

/// Global cursor in logical points (top-left origin of the main display).
#[cfg(target_os = "macos")]
fn cursor_points<R: Runtime>(_w: &WebviewWindow<R>) -> Option<(f64, f64)> {
    use objc2_core_graphics::CGEvent;
    // CGEventCreate + CGEventGetLocation: thread-safe, no main-thread hop, no TCC permission.
    let ev = CGEvent::new(None)?;
    let p = CGEvent::location(Some(&ev));
    Some((p.x, p.y))
}

#[cfg(not(target_os = "macos"))]
fn cursor_points<R: Runtime>(w: &WebviewWindow<R>) -> Option<(f64, f64)> {
    let scale = w.scale_factor().ok()?;
    let c = w.cursor_position().ok()?;
    Some((c.x / scale, c.y / scale))
}

/// Polls 30 Hz while the cursor is near her or moving (smooth hover + eye-follow),
/// 8 Hz when it is far away and still, and not at all while she is hidden.
/// Emits only on change.
fn spawn_cursor_poll<R: Runtime>(window: WebviewWindow<R>, state: Arc<StageState>) {
    let geo = Arc::new(std::sync::RwLock::new(
        read_geometry(&window).unwrap_or_default(),
    ));
    {
        let geo = geo.clone();
        let w = window.clone();
        window.on_window_event(move |ev| {
            let relevant = matches!(
                ev,
                tauri::WindowEvent::Moved(_)
                    | tauri::WindowEvent::Resized(_)
                    | tauri::WindowEvent::ScaleFactorChanged { .. }
            );
            if let (true, Some(g)) = (relevant, read_geometry(&w)) {
                *geo.write().unwrap() = g;
            }
        });
    }
    std::thread::spawn(move || {
        const NEAR: f64 = 160.0; // points around the window that count as "near"
        let mut last = (f64::NAN, f64::NAN, f64::NAN, f64::NAN);
        let mut last_motion = std::time::Instant::now();
        loop {
            if !state.visible.load(Ordering::Relaxed) {
                std::thread::sleep(Duration::from_millis(250));
                continue;
            }
            let Some((cx, cy)) = cursor_points(&window) else {
                std::thread::sleep(Duration::from_millis(125));
                continue;
            };
            let g = *geo.read().unwrap();
            let key = (cx, cy, g.x, g.y);
            let changed = key != last;
            if changed {
                last = key;
                last_motion = std::time::Instant::now();
                let (rx, ry) = (cx - g.x, cy - g.y);
                let inside = rx >= 0.0 && ry >= 0.0 && rx < g.w && ry < g.h;
                let _ = window.emit_to(
                    STAGE,
                    "stage://cursor",
                    CursorEvent {
                        x: rx,
                        y: ry,
                        inside,
                        gx: cx,
                        gy: cy,
                    },
                );
            }
            let near = cx > g.x - NEAR
                && cx < g.x + g.w + NEAR
                && cy > g.y - NEAR
                && cy < g.y + g.h + NEAR;
            let recent = last_motion.elapsed() < Duration::from_secs(1);
            std::thread::sleep(Duration::from_millis(if near || recent { 33 } else { 125 }));
        }
    });
}

#[cfg(test)]
mod parking_tests {
    use super::{
        Area, SavedStagePosition, best_area, clamped_origin, parked_origin, write_position,
    };

    #[test]
    fn fits_stage_at_bottom_right_inside_work_area() {
        assert_eq!(
            parked_origin(0.0, 30.0, 1440.0, 870.0, 360.0, 450.0),
            (1056.0, 450.0)
        );
    }

    #[test]
    fn saved_position_round_trips_as_logical_coordinates() {
        let position = SavedStagePosition {
            x: -640.5,
            y: 128.25,
        };
        let encoded = serde_json::to_string(&position).unwrap();
        let decoded: SavedStagePosition = serde_json::from_str(&encoded).unwrap();
        assert_eq!(decoded.x, position.x);
        assert_eq!(decoded.y, position.y);
    }

    fn area(x: f64, y: f64, w: f64, h: f64) -> Area {
        Area { x, y, w, h }
    }

    #[test]
    fn restores_saved_position_without_letting_stage_leave_work_area() {
        assert_eq!(
            clamped_origin(
                area(900.0, -50.0, 360.0, 450.0),
                area(100.0, 40.0, 1200.0, 800.0)
            ),
            (900.0, 40.0)
        );
        assert_eq!(
            clamped_origin(
                area(5000.0, 5000.0, 400.0, 500.0),
                area(-1200.0, 20.0, 900.0, 700.0)
            ),
            (-700.0, 220.0)
        );
    }

    #[test]
    fn restores_on_the_monitor_that_showed_most_of_the_stage() {
        let main = area(0.0, 25.0, 1440.0, 800.0);
        let left = area(-1920.0, 0.0, 1920.0, 1080.0);
        let areas = [main, left];
        // Slightly under the menu bar, and a little over an edge: still the monitor she was on.
        assert_eq!(
            best_area(area(500.0, 5.0, 360.0, 450.0), &areas),
            Some(main)
        );
        assert_eq!(
            best_area(area(-60.0, 100.0, 360.0, 450.0), &areas),
            Some(main)
        );
        assert_eq!(
            best_area(area(-2000.0, 100.0, 360.0, 450.0), &areas),
            Some(left)
        );
        // That monitor is gone: the caller falls back to the primary one.
        assert_eq!(best_area(area(-1000.0, 100.0, 360.0, 450.0), &[main]), None);
    }

    #[test]
    fn saving_creates_the_folder_and_replaces_the_last_position() {
        let dir = std::env::temp_dir().join(format!("hikari-stage-{}", std::process::id()));
        let path = dir.join("config").join("stage-position.json");
        for x in [12.5, -340.0] {
            write_position(&path, SavedStagePosition { x, y: 8.0 }).unwrap();
            let raw = std::fs::read_to_string(&path).unwrap();
            let saved: SavedStagePosition = serde_json::from_str(&raw).unwrap();
            assert_eq!((saved.x, saved.y), (x, 8.0));
        }
        assert!(!path.with_extension("json.tmp").exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn clamps_stage_on_tiny_or_offset_displays() {
        assert_eq!(
            parked_origin(100.0, 40.0, 250.0, 200.0, 360.0, 450.0),
            (100.0, 40.0)
        );
        assert_eq!(
            parked_origin(-1200.0, 20.0, 900.0, 700.0, 400.0, 500.0),
            (-724.0, 220.0)
        );
    }
}
