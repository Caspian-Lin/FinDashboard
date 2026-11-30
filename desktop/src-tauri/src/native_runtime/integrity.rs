use std::{
    env,
    fs::OpenOptions,
    os::windows::fs::OpenOptionsExt,
    path::{Component, Path},
};

use windows_sys::Win32::{
    Foundation::ERROR_ACCESS_DENIED,
    Storage::FileSystem::{
        FILE_ADD_FILE, FILE_ADD_SUBDIRECTORY, FILE_APPEND_DATA, FILE_DELETE_CHILD,
        FILE_FLAG_BACKUP_SEMANTICS, FILE_WRITE_ATTRIBUTES, FILE_WRITE_DATA, WRITE_DAC,
    },
    UI::Shell::FOLDERID_ProgramFiles,
};

use super::{check_directory, profile_cleanup::known_folder, regular_file};

pub(super) fn is_protected_install(edition: &Path) -> bool {
    let Ok(program_files) = known_folder(&FOLDERID_ProgramFiles) else {
        return false;
    };
    let program_files = dunce::simplified(&program_files);
    let edition = dunce::simplified(edition);
    let Ok(relative) = edition.strip_prefix(program_files) else {
        return false;
    };
    let Ok(executable) = env::current_exe() else {
        return false;
    };
    let executable = dunce::simplified(&executable);
    if edition.parent() != executable.parent() || relative.as_os_str().is_empty() {
        return false;
    }
    let mut path = program_files.to_path_buf();
    if !protected_directory(&path) {
        return false;
    }
    for component in relative.components() {
        if !matches!(component, Component::Normal(_)) {
            return false;
        }
        path.push(component);
        if !protected_directory(&path) {
            return false;
        }
    }
    for relative in [
        "runtime",
        "runtime/app",
        "runtime/python",
        "runtime/postgres",
        "runtime/postgres/bin",
        "runtime/git",
        "runtime/git/cmd",
        "runtime/migrations",
        "runtime/web",
    ] {
        if !protected_directory(&edition.join(relative)) {
            return false;
        }
    }
    let manifest = edition.join(super::MANIFEST);
    regular_file(executable).is_ok()
        && regular_file(&manifest).is_ok()
        && denies_write(
            &manifest,
            false,
            &[
                FILE_WRITE_DATA,
                FILE_APPEND_DATA,
                FILE_WRITE_ATTRIBUTES,
                WRITE_DAC,
            ],
        )
}

fn protected_directory(directory: &Path) -> bool {
    check_directory(directory).is_ok()
        && denies_write(
            directory,
            true,
            &[
                FILE_ADD_FILE,
                FILE_ADD_SUBDIRECTORY,
                FILE_DELETE_CHILD,
                WRITE_DAC,
            ],
        )
}

fn denies_write(path: &Path, directory: bool, rights: &[u32]) -> bool {
    rights.iter().all(|&right| {
        let mut options = OpenOptions::new();
        options.access_mode(right);
        if directory {
            options.custom_flags(FILE_FLAG_BACKUP_SEMANTICS);
        }
        match options.open(path) {
            Ok(_) => false,
            Err(error) => error.raw_os_error() == Some(ERROR_ACCESS_DENIED as i32),
        }
    })
}
