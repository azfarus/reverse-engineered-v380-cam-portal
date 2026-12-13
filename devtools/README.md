# Development helpers

These are the small tools used while working on the portal. None of them is
part of the deployed system, and nothing here is needed to run it.

`preview.py` serves a working copy of the front end locally while proxying every
other request through to the real portal, so the page can be edited and reloaded
without deploying anything. Run it as `python3 preview.py STATIC_DIR UPSTREAM
[PORT]`, pointing `STATIC_DIR` at `portal/static` and `UPSTREAM` at the running
portal.

`rectest.py` exercises the recorder on its own, inside a one-shot container
built from the portal image, writing to a scratch directory instead of the real
recordings. It was written to test the tee that splits the camera stream into
live HLS and recording files.

`sheet.py` builds a contact sheet from recent notification thumbnails in the
portal's database, which is the quickest way to eyeball what the detector has
been firing on.

`browser/` holds Puppeteer tests for the front end: `ui_test.js` and
`ui_test2.js` walk the interface, `live_test.js` and `seek_test.js` check live
playback and seeking, `stall_diag.js` diagnoses playback stalls on a slow link,
`theme_test.js` checks the light and dark themes, and `shots.js` takes the
screenshots. Install the dependencies with `npm install` in that directory
first. The screenshots these produce are not kept in the repository.
