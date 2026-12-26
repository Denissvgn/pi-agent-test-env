kind: upgrade-note
The copy of the project that a run makes no longer uses the file-copy call that also copied macOS file flags and extended attributes. What changes for a user:

- macOS file flags (for example `UF_HIDDEN`) and extended attributes of a project file are no longer copied into the run's copy. The mode and the modification times of files are still kept.
- A run whose protected link targets, together with what those links pass through, take more than 896 KiB in the run's records (about 8,600 targets with short paths, fewer when the links pass through many folders) passed before and is now refused with `too-many-links`, before any stage. Protect fewer paths, or remove the links below them.
- The copy holds one open directory per level of the tree, so a tree deeper than the open-file limit (256 in a default macOS shell) fails where it did not before. Raise the limit in that shell (`ulimit -n`) or reduce the depth of the tree.
