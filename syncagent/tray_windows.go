//go:build windows

package main

import (
	"context"
	"errors"
	"fmt"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf16"
	"unsafe"
)

// Windows notification-area integration, using Win32 directly (no CGO).
// The hidden window and its GetMessage loop always live on one locked OS thread.
const (
	trayWindowClass = "SwimTabSyncNotificationWindow"
	trayIconID      = 1
	trayTimerID     = 1
	trayRefreshMS   = 2000

	wmDestroy       = 0x0002
	wmClose         = 0x0010
	wmNull          = 0x0000
	wmContextMenu   = 0x007b
	wmTimer         = 0x0113
	wmRButtonUp     = 0x0205
	wmLButtonDblClk = 0x0203
	wmApp           = 0x8000
	wmTrayNotify    = wmApp + 11

	nimAdd    = 0x00000000
	nimModify = 0x00000001
	nimDelete = 0x00000002
	nifMsg    = 0x00000001
	nifIcon   = 0x00000002
	nifTip    = 0x00000004

	mfString    = 0x0000
	mfGrayed    = 0x0001
	mfSeparator = 0x0800
	tpmReturn   = 0x0100
	tpmNoNotify = 0x0080
	tpmRight    = 0x0002

	trayMenuOpen = 101
	trayMenuStop = 102
	trayMenuExit = 103

	idiApplication   = 32512
	mbYesNo          = 0x00000004
	mbIconQuestion   = 0x00000020
	mbDefaultButton2 = 0x00000100
	idYes            = 6
)

var (
	trayUser32   = syscall.NewLazyDLL("user32.dll")
	trayShell32  = syscall.NewLazyDLL("shell32.dll")
	trayKernel32 = syscall.NewLazyDLL("kernel32.dll")

	trayDefWindowProc    = trayUser32.NewProc("DefWindowProcW")
	trayRegisterClass    = trayUser32.NewProc("RegisterClassExW")
	trayCreateWindow     = trayUser32.NewProc("CreateWindowExW")
	trayDestroyWindow    = trayUser32.NewProc("DestroyWindow")
	trayIsWindow         = trayUser32.NewProc("IsWindow")
	trayGetMessage       = trayUser32.NewProc("GetMessageW")
	trayTranslateMessage = trayUser32.NewProc("TranslateMessage")
	trayDispatchMessage  = trayUser32.NewProc("DispatchMessageW")
	trayPostMessage      = trayUser32.NewProc("PostMessageW")
	trayPostQuitMessage  = trayUser32.NewProc("PostQuitMessage")
	trayRegisterMessage  = trayUser32.NewProc("RegisterWindowMessageW")
	trayLoadIcon         = trayUser32.NewProc("LoadIconW")
	traySetTimer         = trayUser32.NewProc("SetTimer")
	trayKillTimer        = trayUser32.NewProc("KillTimer")
	trayCreateMenu       = trayUser32.NewProc("CreatePopupMenu")
	trayAppendMenu       = trayUser32.NewProc("AppendMenuW")
	trayDestroyMenu      = trayUser32.NewProc("DestroyMenu")
	trayGetCursorPos     = trayUser32.NewProc("GetCursorPos")
	traySetForeground    = trayUser32.NewProc("SetForegroundWindow")
	trayTrackPopupMenu   = trayUser32.NewProc("TrackPopupMenu")
	trayMessageBox       = trayUser32.NewProc("MessageBoxW")
	trayGetModuleHandle  = trayKernel32.NewProc("GetModuleHandleW")
	trayNotifyIcon       = trayShell32.NewProc("Shell_NotifyIconW")

	// The Win32 callback is process-global. Window-specific state is held in a
	// Go map keyed by HWND, never in GWLP_USERDATA (which would hold a Go pointer).
	trayWindowProcPtr = syscall.NewCallback(trayWindowProc)
	trayWindows       sync.Map
)

type trayPoint struct {
	X int32
	Y int32
}

type trayMessage struct {
	Window   uintptr
	Message  uint32
	WParam   uintptr
	LParam   uintptr
	Time     uint32
	Position trayPoint
	Private  uint32
}

type trayWindowClassEx struct {
	Size       uint32
	Style      uint32
	WindowProc uintptr
	ClassExtra int32
	WndExtra   int32
	Instance   uintptr
	Icon       uintptr
	Cursor     uintptr
	Background uintptr
	MenuName   *uint16
	ClassName  *uint16
	SmallIcon  uintptr
}

// NOTIFYICONDATAW, including the Vista+ tail. cbSize comes from unsafe.Sizeof
// to preserve native pointer alignment for both Windows/amd64 and Windows/386.
type trayNotifyData struct {
	Size        uint32
	Window      uintptr
	ID          uint32
	Flags       uint32
	Callback    uint32
	Icon        uintptr
	Tip         [128]uint16
	State       uint32
	StateMask   uint32
	Info        [256]uint16
	Version     uint32
	InfoTitle   [64]uint16
	InfoFlags   uint32
	GUID        [16]byte
	BalloonIcon uintptr
}

type trayState struct {
	window         uintptr
	icon           trayNotifyData
	status         func() string
	open           func()
	stop           func()
	exit           func()
	taskbarCreated uint32
	lastTooltip    string
}

type trayReady struct {
	window uintptr
	err    error
}

func trayError(operation string, err error) error {
	if err == nil || errors.Is(err, syscall.Errno(0)) {
		return fmt.Errorf("%s: вызов Win32 завершился неуспешно", operation)
	}
	return fmt.Errorf("%s: %w", operation, err)
}

// trayUTF16 fits whole Unicode code points in a fixed-size, NUL-terminated
// Win32 buffer. It never leaves an unmatched UTF-16 surrogate at the end.
func trayUTF16(value string, length int) []uint16 {
	chars := make([]uint16, length)
	n := 0
	for _, r := range value {
		if r == 0 {
			r = ' '
		}
		enc := utf16.Encode([]rune{r})
		if n+len(enc) >= length {
			break
		}
		n += copy(chars[n:], enc)
	}
	return chars
}

func trayStatus(status func() string) (text string) {
	defer func() {
		if recover() != nil {
			text = "Статус временно недоступен"
		}
	}()
	if status != nil {
		text = strings.TrimSpace(status())
	}
	if text == "" {
		text = "Готов к настройке"
	}
	return text
}

func (s *trayState) notification(action uintptr, flags uint32) bool {
	s.icon.Flags = flags
	ok, _, _ := trayNotifyIcon.Call(action, uintptr(unsafe.Pointer(&s.icon)))
	runtime.KeepAlive(&s.icon)
	return ok != 0
}

func (s *trayState) updateTooltip() {
	message := "SwimTab Sync — " + trayStatus(s.status)
	if message == s.lastTooltip {
		return
	}
	copy(s.icon.Tip[:], trayUTF16(message, len(s.icon.Tip)))
	if s.notification(nimModify, nifTip) {
		s.lastTooltip = message
	}
}

func (s *trayState) addIcon() bool {
	copy(s.icon.Tip[:], trayUTF16("SwimTab Sync — "+trayStatus(s.status), len(s.icon.Tip)))
	if !s.notification(nimAdd, nifMsg|nifIcon|nifTip) {
		return false
	}
	s.lastTooltip = "SwimTab Sync — " + trayStatus(s.status)
	return true
}

func trayMenuAppend(menu uintptr, flags uintptr, id uintptr, value string) bool {
	var str *uint16
	if flags&mfSeparator == 0 {
		str, _ = syscall.UTF16PtrFromString(strings.ReplaceAll(value, "\x00", " "))
	}
	result, _, _ := trayAppendMenu.Call(menu, flags, id, uintptr(unsafe.Pointer(str)))
	return result != 0
}

func trayInvoke(callback func()) {
	if callback != nil {
		// Native message processing must never wait for the UI, sync cancellation,
		// or process shutdown to complete.
		go callback()
	}
}

func (s *trayState) showMenu() {
	menu, _, _ := trayCreateMenu.Call()
	if menu == 0 {
		return
	}
	defer trayDestroyMenu.Call(menu)
	trayMenuAppend(menu, mfString|mfGrayed, 0, "Статус: "+trayStatus(s.status))
	trayMenuAppend(menu, mfSeparator, 0, "")
	trayMenuAppend(menu, mfString, trayMenuOpen, "Открыть SwimTab Sync")
	trayMenuAppend(menu, mfString, trayMenuStop, "Остановить синхронизацию")
	trayMenuAppend(menu, mfSeparator, 0, "")
	trayMenuAppend(menu, mfString, trayMenuExit, "Завершить приложение")

	var point trayPoint
	if ok, _, _ := trayGetCursorPos.Call(uintptr(unsafe.Pointer(&point))); ok == 0 {
		return
	}
	traySetForeground.Call(s.window)
	command, _, _ := trayTrackPopupMenu.Call(menu, tpmReturn|tpmNoNotify|tpmRight,
		uintptr(int32(point.X)), uintptr(int32(point.Y)), 0, s.window, 0)
	// Required to let Windows dismiss the notification-area popup reliably.
	trayPostMessage.Call(s.window, wmNull, 0, 0)
	switch command {
	case trayMenuOpen:
		trayInvoke(s.open)
	case trayMenuStop:
		trayInvoke(s.stop)
	case trayMenuExit:
		message, _ := syscall.UTF16PtrFromString("Завершить SwimTab Sync?\n\nПрограмма перестанет работать в фоне и отправлять обновления. Сохранённые настройки останутся. Если включены автозапуск Windows и автовозобновление, программа и синхронизация могут запуститься снова.")
		title, _ := syscall.UTF16PtrFromString("Завершить приложение")
		answer, _, _ := trayMessageBox.Call(s.window, uintptr(unsafe.Pointer(message)), uintptr(unsafe.Pointer(title)), mbYesNo|mbIconQuestion|mbDefaultButton2)
		if answer == idYes {
			trayInvoke(s.exit)
		}
	}
}

func trayWindowProc(window, message, wParam, lParam uintptr) uintptr {
	value, found := trayWindows.Load(window)
	if found {
		s := value.(*trayState)
		switch {
		case s.taskbarCreated != 0 && uint32(message) == s.taskbarCreated:
			// Explorer was restarted: re-add the icon using its existing HWND.
			s.addIcon()
			return 0
		case message == wmTrayNotify:
			switch lParam & 0xFFFF {
			case wmContextMenu, wmRButtonUp:
				s.showMenu()
			case wmLButtonDblClk:
				trayInvoke(s.open)
			}
			return 0
		case message == wmTimer && wParam == trayTimerID:
			s.updateTooltip()
			return 0
		case message == wmClose:
			trayDestroyWindow.Call(window)
			return 0
		case message == wmDestroy:
			trayPostQuitMessage.Call(0)
			return 0
		}
	}
	result, _, _ := trayDefWindowProc.Call(window, message, wParam, lParam)
	return result
}

func runTrayThread(ready chan<- trayReady, done chan<- struct{}, open, stop, exit func(), status func() string) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	defer close(done)

	instance, _, err := trayGetModuleHandle.Call(0)
	if instance == 0 {
		ready <- trayReady{err: trayError("GetModuleHandleW", err)}
		return
	}
	className, _ := syscall.UTF16PtrFromString(trayWindowClass)
	wc := trayWindowClassEx{
		Size:       uint32(unsafe.Sizeof(trayWindowClassEx{})),
		WindowProc: trayWindowProcPtr,
		Instance:   instance,
		ClassName:  className,
	}
	registered, _, registerErr := trayRegisterClass.Call(uintptr(unsafe.Pointer(&wc)))
	if registered == 0 && !errors.Is(registerErr, syscall.Errno(1410)) { // ERROR_CLASS_ALREADY_EXISTS
		ready <- trayReady{err: trayError("RegisterClassExW", registerErr)}
		return
	}
	windowName, _ := syscall.UTF16PtrFromString("SwimTab Sync")
	window, _, createErr := trayCreateWindow.Call(0, uintptr(unsafe.Pointer(className)),
		uintptr(unsafe.Pointer(windowName)), 0, 0, 0, 0, 0, 0, 0, instance, 0)
	if window == 0 {
		ready <- trayReady{err: trayError("CreateWindowExW", createErr)}
		return
	}
	defer func() {
		if alive, _, _ := trayIsWindow.Call(window); alive != 0 {
			trayDestroyWindow.Call(window)
		}
	}()

	icon, _, iconErr := trayLoadIcon.Call(instance, 1) // RT_GROUP_ICON in winres.json
	if icon == 0 {
		// Plain development builds may omit Windows resources.
		icon, _, iconErr = trayLoadIcon.Call(0, idiApplication)
	}
	if icon == 0 {
		ready <- trayReady{err: trayError("LoadIconW", iconErr)}
		return
	}
	taskbarMessage, _, _ := trayRegisterMessage.Call(uintptr(unsafe.Pointer(syscall.StringToUTF16Ptr("TaskbarCreated"))))
	state := &trayState{
		window: window, open: open, stop: stop, exit: exit, status: status,
		taskbarCreated: uint32(taskbarMessage),
		icon: trayNotifyData{
			Size: uint32(unsafe.Sizeof(trayNotifyData{})), Window: window, ID: trayIconID,
			Callback: wmTrayNotify, Icon: icon,
		},
	}
	trayWindows.Store(window, state)
	defer trayWindows.Delete(window)
	if !state.addIcon() {
		ready <- trayReady{err: errors.New("Shell_NotifyIconW: не удалось добавить значок в системный трей")}
		return
	}
	defer state.notification(nimDelete, 0)
	if timer, _, timerErr := traySetTimer.Call(window, trayTimerID, trayRefreshMS, 0); timer == 0 {
		ready <- trayReady{err: trayError("SetTimer", timerErr)}
		return
	}
	defer trayKillTimer.Call(window, trayTimerID)
	ready <- trayReady{window: window}

	var msg trayMessage
	for {
		result, _, _ := trayGetMessage.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if result == 0 || result == ^uintptr(0) {
			break
		}
		trayTranslateMessage.Call(uintptr(unsafe.Pointer(&msg)))
		trayDispatchMessage.Call(uintptr(unsafe.Pointer(&msg)))
	}
}

// startTray shows a native Windows notification icon while ctx is alive.
// The returned cleanup is idempotent, safe from any goroutine, and waits for
// the locked UI thread to exit. Nothing here starts or publishes synchronization.
func startTray(ctx context.Context, open func(), stop func(), exit func(), status func() string) (func(), error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	ready := make(chan trayReady, 1)
	done := make(chan struct{})
	go runTrayThread(ready, done, open, stop, exit, status)
	started := <-ready
	if started.err != nil {
		<-done
		return nil, started.err
	}
	var once sync.Once
	cleanup := func() {
		once.Do(func() {
			// Posting WM_CLOSE is safe from non-UI threads; DestroyWindow is not.
			trayPostMessage.Call(started.window, wmClose, 0, 0)
		})
		select {
		case <-done:
		case <-time.After(3 * time.Second):
			// If a native menu is currently open, it will finish cleanup
			// as soon as the menu returns to the message loop.
		}
	}
	go func() {
		select {
		case <-ctx.Done():
			cleanup()
		case <-done:
		}
	}()
	return cleanup, nil
}
