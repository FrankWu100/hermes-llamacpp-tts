---
name: expressive-speech
description: Compose expressive speech for Fish-compatible local llama.cpp TTS using English emotion, delivery, sound, and pause cues. Use for spoken dialogue, narration, or natural voice replies.
---

# Expressive speech

Use this skill only for requested speech. Do not change the user's node, model, voice, provider, or synthesis parameters to make expressive speech available.

## Check compatibility

Read `llamacpp_tts_get({"action":"status"})` before adding cues. Use them only when the result is successful, the active `provider` is `llamacpp-tts`, and `settings.profile` is `fish` (for example, Drama-3 or S2 Pro). A Fish profile indicates the expected request format, not proof that every cue works on that model or runtime. Custom Fish aliases should be confirmed compatible by the user.

For Basic, unknown, or other providers, do not add these cues. Use normal speech through the user's active provider when appropriate. If the selected node is offline or unavailable, report the issue; never silently switch to a cloud speech service or another model. If the status tool is unavailable, do not assume Fish support.

## Write the spoken script

- Put short English instructions in square brackets before the affected words. Spoken text can be in any language the model supports.
- Prefer familiar cues from the reference below. Short English descriptions such as `[warm and gentle]`, `[slightly excited]`, or `[calm and reassuring]` are also allowed. They are model-dependent, not guaranteed controls.
- Match context and intent. Use a cue only when it improves the delivery; plain text is appropriate for neutral speech. Avoid conflicting cues and use no more than three per sentence, usually one.
- Put sound and pause cues at the intended position. Use short sentences and keep cues next to their affected words to reduce problems when long speech is split into chunks.
- Do not add cues to an exact read-aloud passage unless the user asks for performance direction. Do not put cues in the visible chat reply as dialogue words.
- Do not use paired angle-bracket tags, language tags, phoneme tags, speaker markers, pronunciation dictionaries, or cloud-specific options with this plugin.

## Cue reference

These 43 documented Fish cues are a reference, not a whitelist or a locally verified compatibility guarantee. Start with simple cues; effects vary by model, quantization, voice, and API implementation.

**Emotions (24):** `[happy]`, `[sad]`, `[angry]`, `[excited]`, `[calm]`, `[nervous]`, `[confident]`, `[surprised]`, `[satisfied]`, `[delighted]`, `[scared]`, `[worried]`, `[upset]`, `[frustrated]`, `[depressed]`, `[empathetic]`, `[embarrassed]`, `[disgusted]`, `[moved]`, `[proud]`, `[relaxed]`, `[grateful]`, `[curious]`, `[sarcastic]`.

**Delivery (6):** `[soft tone]`, `[whispering]`, `[emphasis]`, `[in a hurry tone]`, `[shouting]`, `[screaming]`.

**Sounds (11):** `[laughing]`, `[chuckling]`, `[sobbing]`, `[crying loudly]`, `[sighing]`, `[groaning]`, `[panting]`, `[gasping]`, `[yawning]`, `[snoring]`, `[clear throat]`.

**Pauses (2):** `[break]`, `[long-break]`.

## Speak

Pass the annotated script as the `text` argument of Hermes's existing `text_to_speech` tool, using the current profile and selected voice. Keep the cues as ordinary text, not Markdown code. Use one speech tool for the requested words and follow Hermes's normal media delivery. Do not call Fish's cloud tools or claim an effect was heard unless playback was actually verified.

Examples of spoken scripts:

- `[warm and gentle] 早安！今天有幾件事要提醒你。`
- `[excited] All tests passed! [break] We're ready to continue.`
- `[whispering] 這是我們的小秘密。`

If the user says that a cue was spoken literally or had no effect, simplify to a familiar English cue or omit it. Do not repeatedly regenerate without the user's request.

References: [Fish Audio Drama 3 guidance](https://docs.fish.audio/features/text-to-speech/drama-3.md) and [Fish Audio Hermes expressive speech skill](https://github.com/fishaudio/fish-audio-hermes/blob/main/skills/fish-audio-expressive-speech/SKILL.md). This independently written skill adapts their documented cue vocabulary for the local plugin.
