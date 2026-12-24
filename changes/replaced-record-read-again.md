kind: fixed
On Linux, a command that read a registry record while another command replaced it could refuse the record as `Registry record is insecure or unbounded`, although nothing was wrong with the file. Such a record is now opened again. When none of the three attempts gets a current file, the refusal says that the record changed. The inference gateway reads its activation file the same way.
