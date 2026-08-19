-- Drive the macOS open panel: Cmd+Shift+G, type a path, select, confirm.
--
-- This is the hardened version of "20 lines of AppleScript on the file picker".
-- The 20-line version works on a good night and is dangerous on a bad one,
-- because synthetic keystrokes go wherever focus happens to be. If the picker
-- has not opened yet, or the wrong browser is frontmost, this types a filesystem
-- path into whatever DOES have focus — an Instagram caption box, a YouTube
-- title field, a Content Rewards submission form. Every one of those is a real
-- window that is open at this exact point in the run.
--
-- So: no blind delays, and nothing is typed until a picker is confirmed present
-- on the intended process. It waits, verifies, then types. If it cannot verify,
-- it fails loudly and lets the human take the keyboard.
--
-- Usage:
--   osascript cr_picker.applescript "Brave Browser" "/path/to/folder" select-all
--   osascript cr_picker.applescript "Google Chrome" "/path/to/file.mp4" single

on run argv
	if (count of argv) < 2 then
		error "usage: cr_picker.applescript <process name> <path> [select-all|single]"
	end if
	set procName to item 1 of argv
	set targetPath to item 2 of argv
	set selectMode to "select-all"
	if (count of argv) > 2 then set selectMode to item 3 of argv

	-- Refuse a path that does not exist rather than type it and let the panel
	-- silently keep the previous directory selected.
	try
		do shell script "test -e " & quoted form of targetPath
	on error
		error "path does not exist: " & targetPath
	end try

	tell application "System Events"
		if not (exists process procName) then
			error "process not running: " & procName & " — check Brave vs Chrome"
		end if

		-- Wait for the open panel. Polling, not `delay 2`: the panel can take
		-- 4s on a cold start and 200ms warm, and a fixed delay is wrong twice.
		set panelFound to false
		repeat 60 times
			try
				if (exists sheet 1 of window 1 of process procName) then
					set panelFound to true
					exit repeat
				end if
			end try
			delay 0.25
		end repeat

		if not panelFound then
			error "no open panel appeared on " & procName & " within 15s — " & ¬
				"nothing was typed. Take the keyboard."
		end if

		-- Only now is it safe to synthesise keys, and only at this process.
		set frontmost of process procName to true
		delay 0.3

		tell process procName
			-- Go to Folder
			keystroke "g" using {command down, shift down}
			delay 0.6
			keystroke targetPath
			delay 0.4
			key code 36 -- Return: navigate
			delay 1.0

			if selectMode is "select-all" then
				keystroke "a" using {command down}
				delay 0.4
			end if

			key code 36 -- Return: confirm the selection
		end tell
	end tell

	return "ok: " & selectMode & " at " & targetPath
end run
