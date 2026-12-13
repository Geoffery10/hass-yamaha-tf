"""Constants for the Yamaha TF console integration."""

DOMAIN = "yamaha_tf"

DEFAULT_PORT = 49280

#: Number of input channels exposed. A TF1 has 40 InCh parameters, but only the
#: first 16 are physical local inputs; the rest are expansion slots.
IN_CHANNELS = 16
#: Stereo input channels.
ST_IN_CHANNELS = 4
#: Mix buses (Aux 1-20 on a TF1).
MIX_COUNT = 20

PARAM_IN_ON = "MIXER:Current/InCh/Fader/On"
PARAM_IN_LEVEL = "MIXER:Current/InCh/Fader/Level"
PARAM_IN_NAME = "MIXER:Current/InCh/Label/Name"
#: Colour assigned to the channel on the desk, returned as a name like "Blue".
PARAM_IN_COLOR = "MIXER:Current/InCh/Label/Color"
#: Per-bus send from an input channel: x = channel, y = mix bus.
PARAM_IN_TOMIX_ON = "MIXER:Current/InCh/ToMix/On"
PARAM_IN_TOMIX_LEVEL = "MIXER:Current/InCh/ToMix/Level"

PARAM_ST_ON = "MIXER:Current/StInCh/Fader/On"
PARAM_ST_LEVEL = "MIXER:Current/StInCh/Fader/Level"
PARAM_ST_NAME = "MIXER:Current/StInCh/Label/Name"
PARAM_ST_COLOR = "MIXER:Current/StInCh/Label/Color"
PARAM_ST_TOMIX_ON = "MIXER:Current/StInCh/ToMix/On"
PARAM_ST_TOMIX_LEVEL = "MIXER:Current/StInCh/ToMix/Level"

PARAM_MIX_NAME = "MIXER:Current/Mix/Label/Name"
PARAM_MIX_ON = "MIXER:Current/Mix/Fader/On"
PARAM_MIX_LEVEL = "MIXER:Current/Mix/Fader/Level"

#: FX returns feed the mix buses too.
PARAM_FXR_TOMIX_ON = "MIXER:Current/FxRtnCh/ToMix/On"
PARAM_FXR_TOMIX_LEVEL = "MIXER:Current/FxRtnCh/ToMix/Level"

#: The playback channel the music fade drives (CH 16 on a TF1, zero based).
PC_CHANNEL = 15

#: FX returns. Two stereo effects, four channels: Fx1L, Fx1R, Fx2L, Fx2R.
PARAM_FXR_ON = "MIXER:Current/FxRtnCh/Fader/On"
PARAM_FXR_LEVEL = "MIXER:Current/FxRtnCh/Fader/Level"
PARAM_FXR_NAME = "MIXER:Current/FxRtnCh/Label/Name"
PARAM_FXR_COLOR = "MIXER:Current/FxRtnCh/Label/Color"
#: How many FX returns to expose.
FX_RETURNS = 1

#: The stereo master. Independent of the selected mix target: master is master.
PARAM_MASTER_ON = "MIXER:Current/St/Fader/On"
PARAM_MASTER_LEVEL = "MIXER:Current/St/Fader/Level"
PARAM_MASTER_NAME = "MIXER:Current/St/Label/Name"
PARAM_MASTER_COLOR = "MIXER:Current/St/Label/Color"

#: Raw fader integer range: -32768 is -inf, 1000 is +10.00 dB. Units are dB x 100.
LEVEL_MIN_RAW = -32768
LEVEL_MAX_RAW = 1000
#: What a number entity will offer. Below -80 dB the desk is effectively silent.
LEVEL_MIN_DB = -80.0
LEVEL_MAX_DB = 10.0
LEVEL_STEP_DB = 0.5

MANUFACTURER = "Yamaha"
MODEL = "TF series"

MAIN_TARGET_LABEL = "Main"


def resolve_params(mix_target: int | None, *, stereo: bool = False, level: bool = False) -> tuple[str, int]:
    """Pick the parameter and the y index for the current mix target.

    With no target selected the entities drive the channel faders themselves.
    With a target selected they drive that channel's send to one Mix bus, which is
    how the desk's own mix selector behaves.
    """
    if stereo:
        if mix_target is None:
            return (PARAM_ST_LEVEL if level else PARAM_ST_ON), 0
        return (PARAM_ST_TOMIX_LEVEL if level else PARAM_ST_TOMIX_ON), mix_target
    if mix_target is None:
        return (PARAM_IN_LEVEL if level else PARAM_IN_ON), 0
    return (PARAM_IN_TOMIX_LEVEL if level else PARAM_IN_TOMIX_ON), mix_target
