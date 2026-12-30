//! One virtual HID on a private usbredir connection for the life of this QEMU.
//! QEMU listens before the desktop helper connects, including on a retried start.

use crate::host::Profile;
use crate::vm::{Graphics, Vm};
use anyhow::{Context, Result, bail};
use std::path::{Path, PathBuf};
use std::process::Command;

fn helper() -> Command {
    let mut cmd = Command::new("/usr/bin/python3");
    cmd.args(["-I", "-B", "-c", include_str!("clipboard.py")]);
    cmd
}

pub(crate) fn prepare(vm: &Vm) -> Result<PathBuf> {
    if !cfg!(target_os = "linux") || vm.config.graphics() != Graphics::ReimsVgpu {
        bail!("--clipboard needs a Linux desktop and Reims graphics");
    }
    if crate::suspend::saved(vm) {
        bail!("--clipboard needs a fresh boot, not a suspended VM");
    }
    let qemu = crate::install::qemu_binary(vm.config.profile)?;
    if crate::install::has_device(&qemu, "usb-redir") != Some(true) {
        bail!("--clipboard needs a QEMU built with --enable-usb-redir: update reims-ctl and QEMU");
    }
    let adapter = match vm.config.profile {
        Profile::Q35X86_64 => env!("REIMS_CLIPBOARD_X86"),
        Profile::VmappleArm64 => env!("REIMS_CLIPBOARD_ARM"),
    };
    if adapter != "true" {
        bail!("this build lacks the Tahoe clipboard adapter: rebuild the guest set and reims-ctl");
    }
    let probe = crate::ask::ask(helper().arg("--check")).context("check the clipboard helper")?;
    if !probe.status.success() {
        bail!("--clipboard needs a graphical desktop with Python 3, PyGObject and GTK 3");
    }
    socket_path(vm)
}

fn socket_path(vm: &Vm) -> Result<PathBuf> {
    let socket = vm.state_socket().with_extension("hid");
    crate::vm::check_socket_path(&socket)?;
    crate::os::private_dir(socket.parent().context("clipboard socket directory")?)?;
    Ok(socket)
}

fn chardev(socket: &Path) -> Result<String> {
    let path = crate::qemu::opt(socket.to_str().context("non-UTF-8 clipboard socket path")?);
    Ok(format!("socket,id=reims-clip,path={path},server=on,wait=off"))
}

pub(crate) fn attach(args: &mut Vec<String>, socket: &Path, profile: Profile) -> Result<()> {
    // The last controller has the ports kept free at start, even with passthrough devices.
    let controllers = args
        .windows(2)
        .filter(|a| a[0] == "-device" && a[1].starts_with("qemu-xhci,id=xhci"))
        .count();
    let bus = crate::usb::controller_bus(profile, controllers.saturating_sub(1));
    args.extend([
        "-chardev".into(),
        chardev(socket)?,
        "-device".into(),
        format!("usb-redir,id=reims-clipboard,chardev=reims-clip,bus={bus}"),
    ]);
    Ok(())
}

/// QEMU migrates usb-redir itself. Keep that device on restore, with a
/// disconnected socket in this user's current runtime directory. The desktop
/// helper starts only when a fresh boot requested it.
pub(crate) fn restore(vm: &Vm, args: &mut [String]) -> Result<()> {
    if let Some(i) = args.windows(4).position(|a| {
        a[0] == "-chardev"
            && a[1].starts_with("socket,id=reims-clip,path=")
            && a[2] == "-device"
            && a[3].starts_with("usb-redir,id=reims-clipboard,chardev=reims-clip,bus=")
    }) {
        args[i + 1] = chardev(&socket_path(vm)?)?;
    }
    Ok(())
}

pub(crate) fn start(vm: &Vm, socket: &Path, pid: i32) -> Result<()> {
    let mut cmd = helper();
    cmd.arg(socket).arg(pid.to_string());
    let log = std::fs::OpenOptions::new().append(true).open(vm.qemu_log())?;
    crate::os::spawn_detached(cmd, log).context("start clipboard helper")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clipboard_uses_the_last_controller_and_quotes_the_socket() {
        let mut args = vec![
            "-device".into(),
            "qemu-xhci,id=xhci,addr=0x5".into(),
            "-device".into(),
            "qemu-xhci,id=xhci1,addr=0x9".into(),
        ];
        attach(&mut args, Path::new("/a,b/vm.hid"), Profile::Q35X86_64).unwrap();
        assert_eq!(
            args[5],
            "socket,id=reims-clip,path=/a,,b/vm.hid,server=on,wait=off"
        );
        assert_eq!(
            args[7],
            "usb-redir,id=reims-clipboard,chardev=reims-clip,bus=xhci1.0"
        );
    }
}
