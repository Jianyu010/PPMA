- 2026-10-25 — **A reader who reaches the engine dial now hears what happens when that engine
  fails (#773)**: §20 A07 asks for a dial a screen reader can read, and the row was satisfied by
  the half a native control gives for free — the thumb announces its name and its value
  ("API first"). The sentence saying what the preference *does* sits in the `<p>` under the thumb
  and was bound to nothing, so it was reachable only by browsing the page around the control: tab
  to the dial and you heard which end it asks for, and never that a failure of that engine hands
  the ask to the other one. The thumb now carries `aria-describedby="engine-preference-help"` and
  the sentence's own `<span>` carries that id, so the description is read once when the control
  takes focus. A live region (`role="status"`) was rejected because it would read the whole
  sentence again on every arrow key, and folding the sentence into `aria-valuetext` because every
  value would become a paragraph; the description therefore carries the consequence alone, with
  the end's name left out where the value already speaks it.
  `test_a_reader_reaches_the_sentence_that_says_what_happens_when_the_engine_fails` holds the
  reference at both ends and follows it through a move, which also required the stub DOM to model
  `textContent` as the child-replacing assignment it is — stored as a plain field, the one thing a
  description must do, change with the value, was invisible.
