property serverScript : "@SERVER_SCRIPT@"
global serverPid

on run
	set serverPid to "0"
	openAssistant()
end run

-- Clicking the Dock icon while the app is running
on reopen
	openAssistant()
end reopen

on quit
	stopServer()
	continue quit
end quit

on openAssistant()
	try
		set answer to do shell script "/bin/bash " & quoted form of serverScript
		-- 0 means it was already running, so keep the id of any server we started.
		if word 1 of answer is not "0" then set serverPid to word 1 of answer
		do shell script "/usr/bin/open " & quoted form of (text ((offset of " " in answer) + 1) thru -1 of answer)
	on error problem
		activate
		display alert "Assistant could not start" message problem as critical
		quit
	end try
end openAssistant

on stopServer()
	if serverPid is not "0" then
		-- Check the name first, in case the id now belongs to another program.
		do shell script "ps -o command= -p " & serverPid & " | grep -q '/assistant$' && kill " & serverPid & " || true"
		set serverPid to "0"
	end if
end stopServer
