// Windows entry point for the portable Vault Scanner archive.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"
	"unsafe"
)

func launchLog() (*os.File, error) {
	dirs := []string{filepath.Join(os.TempDir(), "VaultScanner")}
	if data := os.Getenv("LOCALAPPDATA"); data != "" {
		dirs = append([]string{filepath.Join(data, "VaultScanner")}, dirs...)
	}
	var err error
	for _, dir := range dirs {
		if err = os.MkdirAll(dir, 0700); err == nil {
			var file *os.File
			if file, err = os.CreateTemp(dir, "vault-scanner-launch-*.log"); err == nil {
				return file, nil
			}
		}
	}
	return nil, err
}

func launch(log *os.File) error {
	launcher, err := os.Executable()
	if err != nil {
		return err
	}
	bundle := filepath.Dir(launcher)
	python := filepath.Join(bundle, "runtime", "pythonw.exe")
	if _, err := os.Stat(python); err != nil {
		return fmt.Errorf("could not find the bundled Python runtime. Extract the full ZIP before launching: %w", err)
	}

	args := append([]string{"-I", "-B", "-X", "faulthandler", launcher}, os.Args[1:]...)
	command := exec.Command(python, args...)
	// Resolve dependencies and relative paths from the extracted portable folder.
	command.Dir = bundle
	command.Stdout = log
	command.Stderr = log
	fmt.Fprintln(log, "Starting the bundled Python runtime.")
	if err := command.Start(); err != nil {
		return fmt.Errorf("Windows could not start the bundled Python runtime: %w", err)
	}
	fmt.Fprintf(log, "Python process ID %d\n", command.Process.Pid)
	if err := command.Wait(); err != nil {
		if failure, ok := err.(*exec.ExitError); ok {
			return fmt.Errorf("the application exited with Windows status 0x%08X", uint32(failure.ExitCode()))
		}
		return err
	}
	return nil
}

func messageBox(message string) {
	dll := syscall.NewLazyDLL("user32.dll")
	dialog := dll.NewProc("MessageBoxW")
	caption, _ := syscall.UTF16PtrFromString("Vault Scanner startup error")
	body, _ := syscall.UTF16PtrFromString(message)
	dialog.Call(0, uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(caption)), 0x10)
}

func main() {
	log, err := launchLog()
	if err != nil {
		messageBox("Vault Scanner could not create its diagnostic log.\n\n" + err.Error())
		os.Exit(1)
	}
	fmt.Fprintf(log, "Vault Scanner launch at %s\n", time.Now().Format(time.RFC3339))
	err = launch(log)
	if err != nil {
		fmt.Fprintln(log, err)
	}
	log.Close()

	if err == nil {
		os.Remove(log.Name())
		return
	}
	path := filepath.Join(filepath.Dir(log.Name()), "startup-error.log")
	if os.Rename(log.Name(), path) != nil {
		path = log.Name()
	}
	messageBox(fmt.Sprintf("Vault Scanner closed.\n\n%s\n\nDiagnostic log\n%s", err, path))
	os.Exit(1)
}
