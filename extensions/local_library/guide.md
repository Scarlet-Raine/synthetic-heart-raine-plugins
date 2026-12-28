# Local Library

Open More > Local Library. Browser uses this site's IndexedDB, even after logout. Server stores a separate SQLite database in the extension data folder. Nothing syncs automatically. Preview UTF-8 .md or .txt files before saving. Undo keeps one prior version. Replacing or restoring a version clears sharing.

Grant same-origin web access only on a trusted installation. Automatic lookup needs prompt.contribute and turn.read_text, which exposes incoming chat text to this extension even when documents are not shared. The local search makes no provider calls. Matching quotes enter the configured chat provider and may persist in traces or replies. Allow SyntH to read covers WebUI. All interfaces includes public groups. Share only public material there. Allow chat access separately enables operator /library searches on WebUI; command responses can be logged.

Fast search requires SQLite FTS5 only. Deep and Multi are optional: build with numpy, tokenizers and onnxruntime in the extension environment and put rank.json, rank.onnx, multi.json and multi.onnx from the old library cache under models in the extension data directory. See library_rank.py for required hashes. No models are downloaded.

## Moving from Core
Use a Core version without the old library hook. Before first use, with the extension offline, run migrate_library.py with Python on a trusted original data/library.sqlite and select the empty extension data folder. Review the count and destination. COPY preserves revisions, undo and grants, refuses an existing file and leaves the original intact. Browser files stay in the original browser profile and origin.
