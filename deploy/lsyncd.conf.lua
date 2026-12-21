-- Live copy: /etc/lsyncd/lsyncd.conf.lua on thecg.net (server 203.161.39.100).
--
-- Any change under /var/www/ or /opt/ starts /usr/local/sbin/thecg-sync.sh a
-- few seconds later. That script mirrors both folders to thecg2
-- (root@153.79.249.91, port 22022) with rsync. On thecg2 it restarts only the
-- service whose own app files changed (not data or cache folders, databases or
-- logs), so live data writes do not drop connections there.
--
-- The mtime check cron (/etc/cron.d/thecg-mtime-sync) runs the same script
-- every 30 seconds as a fallback when the file lists differ, so a missed event
-- or a short network fault cannot leave the two servers apart.
settings {
    logfile      = "/var/log/lsyncd/lsyncd.log",
    statusFile   = "/var/log/lsyncd/lsyncd.status",
    insist       = true,
    nodaemon     = true,
    maxProcesses = 1,
}

local on_change = {
    delay        = 3,
    maxProcesses = 1,
    -- 0 = done. 1 = the other server was not reached, so try again after the
    -- delay. 2, 137 and 143 = the script was stopped or killed; try again.
    -- Any other exit stops lsyncd, and systemd starts it again.
    exitcodes    = { [0] = "ok", [1] = "again", [2] = "again", [137] = "again", [143] = "again" },
    action       = function(inlet)
        local elist = inlet.getEvents(function(e)
            return e.etype ~= "Blanket"
        end)
        spawnShell(elist, "/usr/local/sbin/thecg-sync.sh")
    end
}

sync {
    on_change,
    source = "/var/www/",
    target = "/var/www/",
}

sync {
    on_change,
    source = "/opt/",
    target = "/opt/",
}
