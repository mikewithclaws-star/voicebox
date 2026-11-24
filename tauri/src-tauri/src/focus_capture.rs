//! Captures the focused-UI snapshot at chord-start so auto-paste can land
//! in the user's original text field even after focus drifts during
//! transcription / refinement.
//!
//! We don't try to re-focus a specific sub-element on restore — many apps
//! expose complex focus hierarchies that don't respond consistently to
//! programmatic focus pokes. Bringing the owning *window* to the
//! foreground is enough: the window's own focus manager restores its
//! last-focused field, which is what every well-behaved paste-buffer tool
//! does and what users expect.
//!
//! - **macOS** — `AXUIElementCopyAttributeValue(kAXFocusedUIElement)` +
//!   `AXUIElementGetPid` + NSRunningApplication activation. Activation
//!   uses the cooperative-activation pattern on macOS 14+ (the caller
//!   `yieldActivationToApplication:`s, then the target `activate`s) and
//!   falls back to the pre-Sonoma `activateWithOptions:` on 11–13. See
//!   `activate_pid` for the rationale.
//! - **Windows** — `GetForegroundWindow` + `GetWindowThreadProcessId` for
//!   the top-level HWND and PID; UIAutomation's `IUIAutomation::GetFocusedElement`
//!   for best-effort control-class (skipped silently if COM isn't usable).
//!   Activation walks top-level windows for the saved PID and calls
//!   `SetForegroundWindow`, bracketed by the `AttachThreadInput` dance
//!   so Windows' foreground-lock rules don't silently swallow the
//!   activation into a taskbar flash.
//!
//! PID + bundle id + role are all captured for diagnostics — the bundle
//! id lets step 6 (internal direct injection) detect "focus was inside
//! Voicebox itself" and short-circuit the synthetic-paste path. On
//! Windows, `bundle_id` holds the lowercased exe basename (`"voicebox.exe"`)
//! since there's no equivalent of macOS' reverse-DNS bundle identifier.

#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct FocusSnapshot {
    pub pid: i32,
    pub bundle_id: Option<String>,
    pub role: Option<String>,

    // --- Context awareness (Phase A) ---------------------------------------
    // Every field below is optional and absence is the NORMAL case: many apps
    // expose nothing useful through the accessibility API, and Electron and
    // Chromium hosts often have no selection range at all. Dictation must
    // behave exactly as it did before when all of these are None — context is
    // an enhancement, never a dependency. `serde(default)` so a payload from an
    // older client still deserializes.
    /// Human-readable app name, e.g. "Slack".
    #[serde(default)]
    pub app_name: Option<String>,
    /// Text immediately before the caret, newest-first-trimmed to a cap.
    #[serde(default)]
    pub text_before: Option<String>,
    /// Text immediately after the caret.
    #[serde(default)]
    pub text_after: Option<String>,
    /// The current selection, when there is one.
    #[serde(default)]
    pub selected_text: Option<String>,
}

#[cfg(target_os = "macos")]
use core_foundation_sys::base::{kCFAllocatorDefault, CFRelease};
#[cfg(target_os = "macos")]
use core_foundation_sys::string::{
    kCFStringEncodingUTF8, CFStringCreateWithCString, CFStringGetCString, CFStringGetLength,
    CFStringRef,
};
#[cfg(target_os = "macos")]
use objc::runtime::Object;
#[cfg(target_os = "macos")]
use objc::{class, msg_send, sel, sel_impl};

#[cfg(target_os = "macos")]
type Id = *mut Object;

#[cfg(target_os = "macos")]
mod ffi {
    use core_foundation_sys::base::CFTypeRef;
    use core_foundation_sys::string::CFStringRef;

    pub type AXError = i32;
    pub const AX_ERROR_SUCCESS: AXError = 0;
    pub type AXUIElementRef = *const std::ffi::c_void;
    pub type Pid = i32;

    #[link(name = "ApplicationServices", kind = "framework")]
    extern "C" {
        pub fn AXUIElementCreateSystemWide() -> AXUIElementRef;
        pub fn AXUIElementCopyAttributeValue(
            element: AXUIElementRef,
            attribute: CFStringRef,
            value: *mut CFTypeRef,
        ) -> AXError;
        pub fn AXUIElementGetPid(element: AXUIElementRef, pid: *mut Pid) -> AXError;
        /// Unwraps an `AXValue`. `AXSelectedTextRange` arrives wrapped in one
        /// rather than as a plain CFType, so it cannot be read like a string.
        pub fn AXValueGetValue(
            value: AXUIElementRef,
            the_type: u32,
            value_ptr: *mut std::ffi::c_void,
        ) -> bool;
    }

    /// `kAXValueCFRangeType` from AXValue.h. The AXValueType enum is
    /// Illegal=0, CGPoint=1, CGSize=2, CGRect=3, CFRange=4, AXError=5.
    pub const AX_VALUE_CF_RANGE_TYPE: u32 = 4;

    #[repr(C)]
    #[derive(Debug, Clone, Copy, Default)]
    pub struct CFRange {
        pub location: isize,
        pub length: isize,
    }
    // AX attribute keys are exposed as C macros that expand to CFSTR(...)
    // literals, not as linkable symbols — build the CFStrings at runtime
    // instead (see `cf_string_const` in focus_capture.rs).
}

#[cfg(target_os = "macos")]
struct AutoreleasePool {
    pool: Id,
}

#[cfg(target_os = "macos")]
impl AutoreleasePool {
    unsafe fn new() -> Self {
        let pool: Id = msg_send![class!(NSAutoreleasePool), alloc];
        let pool: Id = msg_send![pool, init];
        Self { pool }
    }
}

#[cfg(target_os = "macos")]
impl Drop for AutoreleasePool {
    fn drop(&mut self) {
        unsafe {
            let _: () = msg_send![self.pool, drain];
        }
    }
}

#[cfg(target_os = "macos")]
unsafe fn ns_string_to_rust(s: Id) -> Option<String> {
    if s.is_null() {
        return None;
    }
    let bytes: *const i8 = msg_send![s, UTF8String];
    if bytes.is_null() {
        return None;
    }
    std::ffi::CStr::from_ptr(bytes)
        .to_str()
        .ok()
        .map(|x| x.to_owned())
}

/// Build a `+1` retained CFString from an ASCII constant. Caller owns the
/// returned reference and must `CFRelease` it. Used for AX attribute keys
/// (`"AXFocusedUIElement"`, `"AXRole"`) because those aren't exported as
/// linker symbols — Apple ships them as `CFSTR(...)` macros.
#[cfg(target_os = "macos")]
unsafe fn cf_string_const(s: &str) -> Option<CFStringRef> {
    let cstr = std::ffi::CString::new(s).ok()?;
    let result = CFStringCreateWithCString(kCFAllocatorDefault, cstr.as_ptr(), kCFStringEncodingUTF8);
    if result.is_null() {
        None
    } else {
        Some(result)
    }
}

#[cfg(target_os = "macos")]
unsafe fn cfstring_to_rust(s: CFStringRef) -> Option<String> {
    if s.is_null() {
        return None;
    }
    let len = CFStringGetLength(s);
    if len == 0 {
        return Some(String::new());
    }
    // CFStringGetLength is in UTF-16 code units; UTF-8 can need up to 4
    // bytes per unit plus the trailing NUL.
    let max_bytes = (len * 4 + 1) as usize;
    let mut buf = vec![0u8; max_bytes];
    let ok = CFStringGetCString(
        s,
        buf.as_mut_ptr() as *mut i8,
        max_bytes as isize,
        kCFStringEncodingUTF8,
    );
    if ok == 0 {
        return None;
    }
    let cstr = std::ffi::CStr::from_ptr(buf.as_ptr() as *const i8);
    cstr.to_str().ok().map(|x| x.to_owned())
}

#[cfg(target_os = "macos")]
unsafe fn bundle_id_for_pid(pid: i32) -> Option<String> {
    let _pool = AutoreleasePool::new();
    let app: Id = msg_send![
        class!(NSRunningApplication),
        runningApplicationWithProcessIdentifier: pid
    ];
    if app.is_null() {
        return None;
    }
    let bundle: Id = msg_send![app, bundleIdentifier];
    ns_string_to_rust(bundle)
}

/// Caps on the context text.
///
/// Applied here as well as server-side: an unbounded `AXValue` on a large
/// document would be a multi-megabyte string crossing the IPC boundary on every
/// chord.
#[cfg(target_os = "macos")]
pub const MAX_TEXT_BEFORE: usize = 1200;
#[cfg(target_os = "macos")]
pub const MAX_TEXT_AFTER: usize = 400;
#[cfg(target_os = "macos")]
pub const MAX_SELECTED_TEXT: usize = 1200;

/// Reads a string-valued AX attribute. Any failure is `None` — every context
/// field is optional.
#[cfg(target_os = "macos")]
unsafe fn copy_string_attribute(element: ffi::AXUIElementRef, name: &str) -> Option<String> {
    use ffi::*;
    let attr = cf_string_const(name)?;
    let _attr_guard = scopeguard::guard(attr, |s| CFRelease(s as *const std::ffi::c_void));

    let mut value: *const std::ffi::c_void = std::ptr::null();
    let err = AXUIElementCopyAttributeValue(element, attr, &mut value as *mut _);
    if err != AX_ERROR_SUCCESS || value.is_null() {
        return None;
    }
    let _value_guard = scopeguard::guard(value, |v| CFRelease(v));
    cfstring_to_rust(value as CFStringRef)
}

/// Reads `AXSelectedTextRange`, unwrapping the `AXValue` it arrives in.
#[cfg(target_os = "macos")]
unsafe fn copy_selected_range(element: ffi::AXUIElementRef) -> Option<(usize, usize)> {
    use ffi::*;
    let attr = cf_string_const("AXSelectedTextRange")?;
    let _attr_guard = scopeguard::guard(attr, |s| CFRelease(s as *const std::ffi::c_void));

    let mut value: *const std::ffi::c_void = std::ptr::null();
    let err = AXUIElementCopyAttributeValue(element, attr, &mut value as *mut _);
    if err != AX_ERROR_SUCCESS || value.is_null() {
        return None;
    }
    let _value_guard = scopeguard::guard(value, |v| CFRelease(v));

    let mut range = CFRange::default();
    let ok = AXValueGetValue(
        value,
        AX_VALUE_CF_RANGE_TYPE,
        &mut range as *mut CFRange as *mut std::ffi::c_void,
    );
    if !ok || range.location < 0 || range.length < 0 {
        return None;
    }
    Some((range.location as usize, range.length as usize))
}

/// True when the focused element is a password field.
///
/// Checked explicitly rather than trusting apps to withhold the value: a
/// password must never reach a transcript, a prompt, or a log.
#[cfg(target_os = "macos")]
unsafe fn is_secure_field(element: ffi::AXUIElementRef) -> bool {
    matches!(
        copy_string_attribute(element, "AXSubrole").as_deref(),
        Some("AXSecureTextField")
    )
}

#[cfg(target_os = "macos")]
fn clip_tail(text: &str, limit: usize) -> String {
    let count = text.chars().count();
    if count <= limit {
        return text.to_string();
    }
    text.chars().skip(count - limit).collect()
}

#[cfg(target_os = "macos")]
fn clip_head(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

/// The focused field's text, split around the caret.
///
/// AX string offsets are UTF-16 code units, so the split is done on a UTF-16
/// view and converted back — slicing UTF-8 bytes at a UTF-16 index would
/// corrupt any text containing non-ASCII.
#[cfg(target_os = "macos")]
unsafe fn read_focus_text(element: ffi::AXUIElementRef) -> (Option<String>, Option<String>, Option<String>) {
    if is_secure_field(element) {
        return (None, None, None);
    }

    let selected = copy_string_attribute(element, "AXSelectedText")
        .filter(|s| !s.is_empty())
        .map(|s| clip_head(&s, MAX_SELECTED_TEXT));

    let value = match copy_string_attribute(element, "AXValue") {
        Some(v) if !v.is_empty() => v,
        _ => return (None, None, selected),
    };

    let (location, length) = match copy_selected_range(element) {
        Some(range) => range,
        // No caret information: the whole field is still useful as "before".
        None => return (Some(clip_tail(&value, MAX_TEXT_BEFORE)), None, selected),
    };

    let units: Vec<u16> = value.encode_utf16().collect();
    let start = location.min(units.len());
    let end = start.saturating_add(length).min(units.len());

    let before = String::from_utf16_lossy(&units[..start]);
    let after = String::from_utf16_lossy(&units[end..]);

    (
        if before.is_empty() { None } else { Some(clip_tail(&before, MAX_TEXT_BEFORE)) },
        if after.is_empty() { None } else { Some(clip_head(&after, MAX_TEXT_AFTER)) },
        selected,
    )
}

/// The app's human-readable name, for "you are dictating into Slack".
#[cfg(target_os = "macos")]
unsafe fn app_name_for_pid(pid: i32) -> Option<String> {
    let _pool = AutoreleasePool::new();
    let app: Id = msg_send![
        class!(NSRunningApplication),
        runningApplicationWithProcessIdentifier: pid
    ];
    if app.is_null() {
        return None;
    }
    let name: Id = msg_send![app, localizedName];
    ns_string_to_rust(name)
}

/// Read the system-wide focused UI element's PID, bundle id, and AX role.
///
/// Returns an error when no element is focused (e.g. Dock has focus) or
/// when Accessibility permission is missing — `AXUIElementCopyAttributeValue`
/// returns `-25204 kAXErrorAPIDisabled` in that case.
#[cfg(target_os = "macos")]
pub fn capture_focus() -> Result<FocusSnapshot, String> {
    use ffi::*;
    unsafe {
        let system_wide = AXUIElementCreateSystemWide();
        if system_wide.is_null() {
            return Err("AXUIElementCreateSystemWide returned null".into());
        }
        let _sys_guard = scopeguard::guard(system_wide, |e| {
            CFRelease(e as *const std::ffi::c_void)
        });

        let focused_attr = cf_string_const("AXFocusedUIElement")
            .ok_or("Failed to build AXFocusedUIElement CFString")?;
        let _focused_attr_guard =
            scopeguard::guard(focused_attr, |s| CFRelease(s as *const std::ffi::c_void));

        let mut focused: *const std::ffi::c_void = std::ptr::null();
        let err = AXUIElementCopyAttributeValue(
            system_wide,
            focused_attr,
            &mut focused as *mut _,
        );
        if err != AX_ERROR_SUCCESS || focused.is_null() {
            return Err(format!(
                "No focused element (AXError {}). Verify Accessibility permission is granted and a focused text field exists.",
                err
            ));
        }
        let _focus_guard = scopeguard::guard(focused, |e| CFRelease(e));

        let focused_elem = focused as AXUIElementRef;

        let mut pid: Pid = 0;
        let err = AXUIElementGetPid(focused_elem, &mut pid);
        if err != AX_ERROR_SUCCESS {
            return Err(format!("AXUIElementGetPid failed (AXError {})", err));
        }

        let role = {
            let role_attr = cf_string_const("AXRole");
            match role_attr {
                Some(role_attr) => {
                    let _role_attr_guard = scopeguard::guard(role_attr, |s| {
                        CFRelease(s as *const std::ffi::c_void)
                    });
                    let mut role_value: *const std::ffi::c_void = std::ptr::null();
                    let err = AXUIElementCopyAttributeValue(
                        focused_elem,
                        role_attr,
                        &mut role_value as *mut _,
                    );
                    if err == AX_ERROR_SUCCESS && !role_value.is_null() {
                        let _role_guard = scopeguard::guard(role_value, |e| CFRelease(e));
                        cfstring_to_rust(role_value as CFStringRef)
                    } else {
                        None
                    }
                }
                None => None,
            }
        };

        let bundle_id = bundle_id_for_pid(pid);
        let app_name = app_name_for_pid(pid);
        let (text_before, text_after, selected_text) = read_focus_text(focused_elem);

        Ok(FocusSnapshot {
            pid,
            bundle_id,
            role,
            app_name,
            text_before,
            text_after,
            selected_text,
        })
    }
}

/// Bring the app owning `pid` to the foreground, re-activating its
/// last-focused window. Paired with [`capture_focus`] at chord-start so a
/// post-transcription synthetic ⌘V lands where the user started, not
/// wherever focus drifted to during the transcribe / refine window.
///
/// macOS 14 (Sonoma) deprecated `activateWithOptions:` in favour of a
/// cooperative-activation pattern: the caller first invokes
/// `yieldActivationToApplication:` on its own `NSRunningApplication` to
/// grant the target activation rights, then the target's `activate`
/// succeeds against the tightened Sonoma foreground rules. Without the
/// yield, `activate` on 14+ sometimes silently fails or only bounces the
/// dock icon — exactly the "paste lands in the wrong app" symptom we're
/// trying to prevent. The yield is discovered at runtime via
/// `respondsToSelector:` so we don't need an operatingSystemVersion probe
/// and the pre-Sonoma path stays identical.
///
/// The BOOL return of both `activate` and `activateWithOptions:` is now
/// propagated — if the system refuses activation (target quit mid-
/// transcription, trust revoked, cooperative-activation refused) the
/// caller aborts before clobbering the clipboard.
#[cfg(target_os = "macos")]
pub fn activate_pid(pid: i32) -> Result<(), String> {
    unsafe {
        let _pool = AutoreleasePool::new();
        let target: Id = msg_send![
            class!(NSRunningApplication),
            runningApplicationWithProcessIdentifier: pid
        ];
        if target.is_null() {
            return Err(format!("No running application for PID {}", pid));
        }

        let activated: bool = if can_yield_activation() {
            let current: Id =
                msg_send![class!(NSRunningApplication), currentApplication];
            if !current.is_null() {
                let _: () = msg_send![current, yieldActivationToApplication: target];
            }
            msg_send![target, activate]
        } else {
            // NSApplicationActivateIgnoringOtherApps = 1 << 1 = 2.
            msg_send![target, activateWithOptions: 2u64]
        };

        if !activated {
            return Err(format!(
                "NSRunningApplication activate returned false for PID {} — the target may have quit mid-transcription, Accessibility is no longer trusted, or the system refused cooperative activation.",
                pid
            ));
        }
        Ok(())
    }
}

/// `true` when `NSRunningApplication` responds to
/// `yieldActivationToApplication:` — the macOS 14+ discriminator for the
/// cooperative-activation APIs. Cached since the answer doesn't change
/// over a process's lifetime and the objc_msgSend probe is otherwise
/// repeated on every paste.
#[cfg(target_os = "macos")]
fn can_yield_activation() -> bool {
    use std::sync::OnceLock;
    static CACHED: OnceLock<bool> = OnceLock::new();
    *CACHED.get_or_init(|| unsafe {
        let current: Id = msg_send![class!(NSRunningApplication), currentApplication];
        if current.is_null() {
            return false;
        }
        let responds: bool = msg_send![
            current,
            respondsToSelector: sel!(yieldActivationToApplication:)
        ];
        responds
    })
}

#[cfg(target_os = "windows")]
mod win {
    use std::path::Path;

    use windows::core::{IUnknown, BOOL, BSTR, PWSTR};
    use windows::Win32::Foundation::{CloseHandle, HWND, LPARAM};
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
    };
    use windows::Win32::System::Threading::{
        AttachThreadInput, GetCurrentThreadId, OpenProcess, QueryFullProcessImageNameW,
        PROCESS_NAME_FORMAT, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::Accessibility::{CUIAutomation, IUIAutomation, IUIAutomationElement};
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetForegroundWindow, GetWindow, GetWindowThreadProcessId, IsWindowVisible,
        SetForegroundWindow, GW_OWNER,
    };

    /// Read the PID that owns `hwnd`. Returns 0 on failure.
    pub unsafe fn hwnd_pid(hwnd: HWND) -> u32 {
        let mut pid: u32 = 0;
        let _ = GetWindowThreadProcessId(hwnd, Some(&mut pid as *mut _));
        pid
    }

    /// Query a PID's executable path and return its lowercased basename
    /// (e.g. `"voicebox.exe"`). This is the Windows analogue of macOS'
    /// `bundleIdentifier`, just less globally unique — two apps with the
    /// same exe name can collide, but that's rare enough to accept for
    /// the self-paste short-circuit.
    pub fn exe_basename(pid: u32) -> Option<String> {
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
            let mut buf = [0u16; 1024];
            let mut size = buf.len() as u32;
            let ok = QueryFullProcessImageNameW(
                handle,
                PROCESS_NAME_FORMAT(0),
                PWSTR(buf.as_mut_ptr()),
                &mut size,
            );
            let _ = CloseHandle(handle);
            if ok.is_err() || size == 0 {
                return None;
            }
            let full = String::from_utf16(&buf[..size as usize]).ok()?;
            let basename = Path::new(&full)
                .file_name()
                .and_then(|s| s.to_str())
                .map(|s| s.to_ascii_lowercase())?;
            Some(basename)
        }
    }

    /// Best-effort `UIAutomation::GetFocusedElement().CurrentClassName()`.
    /// Returns `None` when COM init, CoCreateInstance, or any UIA call
    /// fails — role info is nice-to-have, not load-bearing for paste.
    pub fn focused_control_class() -> Option<String> {
        unsafe {
            // MTA per-thread init. Ignore HRESULT: S_OK / S_FALSE /
            // RPC_E_CHANGED_MODE are all benign for our uses here, and
            // we deliberately never call CoUninitialize (the Tauri
            // runtime thread lives for the life of the process, so
            // leaving COM init in place is fine).
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);

            let automation: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None::<&IUnknown>, CLSCTX_INPROC_SERVER).ok()?;
            let element: IUIAutomationElement = automation.GetFocusedElement().ok()?;
            // UIAutomationElement's CurrentClassName allocates a BSTR
            // the caller has to drop. `BSTR` in `windows` crate is a
            // Drop-wrapped owned string, so just returning `.to_string()`
            // is safe.
            let class: BSTR = element.CurrentClassName().ok()?;
            let s = class.to_string();
            if s.is_empty() {
                None
            } else {
                Some(s)
            }
        }
    }

    /// Find a visible top-level window owned by `pid`. Returns the first
    /// match via `EnumWindows`. Top-level ≡ no owner window.
    pub fn find_top_level_window(pid: u32) -> Option<HWND> {
        struct Ctx {
            target_pid: u32,
            found: Option<HWND>,
        }
        let mut ctx = Ctx {
            target_pid: pid,
            found: None,
        };
        unsafe extern "system" fn callback(hwnd: HWND, lparam: LPARAM) -> BOOL {
            let ctx = &mut *(lparam.0 as *mut Ctx);
            if hwnd_pid(hwnd) != ctx.target_pid {
                return BOOL(1);
            }
            // Skip tool windows / invisible shells. `GetWindow(GW_OWNER)`
            // is non-null for modal dialogs and other secondary windows;
            // we want the real app frame, which has no owner.
            if !IsWindowVisible(hwnd).as_bool() {
                return BOOL(1);
            }
            if !GetWindow(hwnd, GW_OWNER).unwrap_or(HWND(std::ptr::null_mut())).is_invalid() {
                return BOOL(1);
            }
            ctx.found = Some(hwnd);
            BOOL(0)
        }
        unsafe {
            let _ = EnumWindows(
                Some(callback),
                LPARAM(&mut ctx as *mut _ as isize),
            );
        }
        ctx.found
    }

    /// Bring `hwnd` to the foreground reliably.
    ///
    /// Plain `SetForegroundWindow` loses to Windows' foreground-lock
    /// rules — when our process isn't already foreground it can't hand
    /// focus to another app. The documented workaround is to attach the
    /// current thread's input queue to the current foreground window's
    /// thread for the duration of the call, which temporarily lets us
    /// share that thread's "last user activity" stamp.
    pub fn activate_hwnd(hwnd: HWND) -> Result<(), String> {
        unsafe {
            let fg = GetForegroundWindow();
            if fg == hwnd {
                return Ok(());
            }

            let our_thread = GetCurrentThreadId();
            let fg_thread = if fg.is_invalid() {
                0
            } else {
                let mut _pid: u32 = 0;
                GetWindowThreadProcessId(fg, Some(&mut _pid as *mut _))
            };

            let attached = fg_thread != 0
                && fg_thread != our_thread
                && AttachThreadInput(our_thread, fg_thread, true).as_bool();

            let ok = SetForegroundWindow(hwnd).as_bool();

            if attached {
                let _ = AttachThreadInput(our_thread, fg_thread, false);
            }

            if !ok {
                return Err(format!(
                    "SetForegroundWindow failed for HWND {:?} — Windows foreground-lock may have denied the activation.",
                    hwnd.0
                ));
            }
            Ok(())
        }
    }
}

#[cfg(target_os = "windows")]
pub fn capture_focus() -> Result<FocusSnapshot, String> {
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_invalid() {
            return Err(
                "GetForegroundWindow returned null — the desktop has no focused window (secure attention sequence, lock screen, or no user session)."
                    .into(),
            );
        }
        let pid = win::hwnd_pid(hwnd);
        if pid == 0 {
            return Err("GetWindowThreadProcessId returned PID 0 for the foreground window".into());
        }
        let bundle_id = win::exe_basename(pid);
        let role = win::focused_control_class();
        Ok(FocusSnapshot {
            pid: pid as i32,
            bundle_id,
            role,
            // Context reading is macOS-only for now; UI Automation is the
            // Windows equivalent and is not wired up yet.
            ..Default::default()
        })
    }
}

#[cfg(target_os = "windows")]
pub fn activate_pid(pid: i32) -> Result<(), String> {
    if pid <= 0 {
        return Err(format!("Cannot activate invalid PID {pid}"));
    }
    let hwnd = win::find_top_level_window(pid as u32)
        .ok_or_else(|| format!("No visible top-level window for PID {pid}"))?;
    win::activate_hwnd(hwnd)
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
pub fn capture_focus() -> Result<FocusSnapshot, String> {
    Err("focus capture is not yet implemented on this platform".into())
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
pub fn activate_pid(_pid: i32) -> Result<(), String> {
    Err("app activation is not yet implemented on this platform".into())
}

#[cfg(all(test, target_os = "macos"))]
mod context_tests {
    use super::*;

    // The caret split and the caps are the parts of context reading testable
    // without a live accessibility session, and they are where the subtle bugs
    // live: AX offsets are UTF-16 code units, so anything that slices UTF-8
    // bytes at those indices corrupts non-ASCII text.

    #[test]
    fn clip_head_keeps_the_front() {
        assert_eq!(clip_head("hello", 3), "hel");
        assert_eq!(clip_head("hi", 10), "hi");
        assert_eq!(clip_head("", 5), "");
    }

    #[test]
    fn clip_tail_keeps_the_end_nearest_the_caret() {
        assert_eq!(clip_tail("hello", 3), "llo");
        assert_eq!(clip_tail("hi", 10), "hi");
        assert_eq!(clip_tail("", 5), "");
    }

    #[test]
    fn clipping_never_splits_a_character() {
        assert_eq!(clip_tail("héllo wörld", 5), "wörld");
        assert_eq!(clip_head("héllo", 2), "hé");
        assert_eq!(clip_head("😀😀😀", 2), "😀😀");
        assert_eq!(clip_tail("😀😀😀", 1), "😀");
    }

    #[test]
    fn utf16_offsets_split_where_the_accessibility_api_means() {
        // "a😀b" is 3 chars and 6 UTF-8 bytes, but 4 UTF-16 units: the emoji is
        // a surrogate pair. A caret at offset 3 sits just after the emoji.
        let value = "a😀b";
        let units: Vec<u16> = value.encode_utf16().collect();
        assert_eq!(units.len(), 4);
        assert_eq!(value.len(), 6, "byte length differs from UTF-16 length");
        assert_eq!(String::from_utf16_lossy(&units[..3]), "a😀");
        assert_eq!(String::from_utf16_lossy(&units[3..]), "b");
    }

    #[test]
    fn a_caret_past_the_end_is_clamped() {
        // Defensive: AX can report a stale range after the field changed.
        let units: Vec<u16> = "short".encode_utf16().collect();
        let start = 999usize.min(units.len());
        let end = start.saturating_add(50).min(units.len());
        assert_eq!(start, units.len());
        assert_eq!(String::from_utf16_lossy(&units[..start]), "short");
        assert_eq!(String::from_utf16_lossy(&units[end..]), "");
    }

    #[test]
    fn caps_are_ordered_sensibly() {
        // More room before the caret than after: what precedes the cursor is
        // what the speaker is continuing from.
        assert!(MAX_TEXT_BEFORE > MAX_TEXT_AFTER);
        assert!(MAX_SELECTED_TEXT > 0);
    }

    #[test]
    fn a_snapshot_defaults_to_no_context() {
        // The no-context path must be representable: it is the normal case for
        // apps that expose nothing useful.
        let snapshot = FocusSnapshot::default();
        assert!(snapshot.app_name.is_none());
        assert!(snapshot.text_before.is_none());
        assert!(snapshot.text_after.is_none());
        assert!(snapshot.selected_text.is_none());
    }
}
