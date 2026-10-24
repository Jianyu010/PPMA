- 2026-10-24 — **A file the local model does not read keeps its file and changes engine (#773
  §20 R13)**: §10.3 step 2 removes candidates on capability before the dial picks a first
  target, and the capability this build did not read was media. A reviewed catalog entry now
  declares which classes its model reads (the three shipped models declare text only), and that
  declaration travels catalog entry → install request → record → the view routing reads,
  so the rule uses this model's own claim rather than whatever the catalog says today. When an
  ask carries an image or a PDF the declaration does not include, the local target is dropped and
  the API answers with the attachment whole — never a dropped attachment and never a reworded
  question. A mixed ask is judged by every class it carries, so a picture beside a PDF needs a
  model that reads both. An unknown set never blocks: an attach, a model the owner already held
  and a record for another model all answer "not known", so a vision model brought by the owner
  keeps being asked with pictures. The refusal is a new switch reason, `no-media`, and the shadow
  sampler skips such a pair under the same name rather than comparing an answer to the text alone.
  Part of #773.
