"""The ask contract: how this build asks, as one short digest a profile can be bucketed by.

§20 E04 asks that a change of ``model/quant/runtime/template/framing/schema`` retire the old
profile instead of letting the new build inherit the old score. A pair already names its engines
(``EngineIdentity.key``: ``provider/model@digest``), which covers the model and its quantization.
What that leaves uncovered is everything else that decides how the model is asked: the template
and framing this build renders, the task, the answer shape, and whether the shape is already in
the instructions. Two templates over the same installed bytes would otherwise be one profile, and
the old score would be read as evidence about a prompt nobody sent any more.

So a pair records the digest of that contract, and a profile row belongs to one contract
(``shadow_profile.profiles``). A pair recorded under another contract — one drawn before a
template, framing or schema change — is a row of its own, which is what makes an old profile
unable to lend its score to a new build.

The digest deliberately leaves out the owner's words: the question, the context blocks, the
history and the attachments. Those are the *sample*, not the contract. Folding them in would make
every request its own row and no evidence would ever pool, which is the opposite failure: a score
that can never be earned is as misleading as one that is inherited.

``FRAMING_VERSION`` (``_render``) is the part no request can express: an edit to a literal this
build renders. Everything else is derived from the request itself, so a change to a task's
instructions or to a schema is caught without anyone remembering to bump a number.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ppma.hyper_agent.adapters.agents._render import FRAMING_VERSION as FRAMING_VERSION
from ppma.hyper_agent.ports import AnswerShape, AskRequest, JsonShape, OptionsShape

CONTRACT_HEX = 16
"""How much of the SHA-256 digest a contract keeps: 64 bits, enough to tell two builds apart."""


def contract_key(request: AskRequest) -> str:
    """The digest of the contract ``request`` is asked under: framing, task, instructions, shape.

    Two turns that differ in their words but are asked the same way share a digest, and a change
    to the framing version, the task, the instructions or what the answer must look like gives
    every later turn a new one. The shape is in it structurally — the JSON schema or the option
    list, not the instruction rendered from them — so rewording the shape instruction and changing
    what is actually required do not collide.
    """
    material = json.dumps(
        [
            FRAMING_VERSION,
            request.task,
            request.instructions,
            _shape_material(request.shape),
            request.shape_in_instructions,
        ],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        # A schema holding something JSON cannot type is still a schema this build asks under, and
        # the two sides of the comparison fall back to the same text: the digest stays stable and
        # a draw never fails over its own bookkeeping.
        default=str,
    )
    return hashlib.sha256(material.encode()).hexdigest()[:CONTRACT_HEX]


def _shape_material(shape: AnswerShape) -> Any:
    """What the request demands of the answer, as material the digest can carry."""
    if isinstance(shape, JsonShape):
        return ["json", shape.schema]
    if isinstance(shape, OptionsShape):
        return ["options", list(shape.options)]
    return ["text"]
