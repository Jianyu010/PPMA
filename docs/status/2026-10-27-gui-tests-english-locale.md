- 2026-10-27 — **The GUI tests pass on a non-English host (#1277)**: `tests/conftest.py` pins
  `LC_ALL`/`LANG` to `en_US.UTF-8` for every test, so the `node` the GUI tests start reports
  `navigator.languages` as English and `i18n.js` renders the English text the tests look for. A zh-CN
  machine no longer sees ~67 GUI tests fail with a bare `TypeError`;
  `test_gui_tests_speak_english_on_a_chinese_host` runs a GUI test under `LC_ALL=zh_CN.UTF-8` and
  goes red if the pin is lost. The GUI's own language choice is unchanged.
