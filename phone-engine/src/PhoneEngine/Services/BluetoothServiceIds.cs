namespace PhoneEngine.Services;

public static class BluetoothServiceIds
{
    public static readonly Guid MapMessageAccessServer = FromShortId(0x1132);
    public static readonly Guid PbapPhoneBookServer = FromShortId(0x112F);
    public static readonly Guid HandsFree = FromShortId(0x111E);
    public static readonly Guid HandsFreeAudioGateway = FromShortId(0x111F);
    public static readonly Guid HeadsetAudioGateway = FromShortId(0x1112);

    public static readonly Guid ObexMapMasTarget = Guid.Parse("BB582B40-420C-11DB-B0DE-0800200C9A66");
    public static readonly Guid ObexPbapPseTarget = Guid.Parse("796135F0-F0C5-11D8-0966-0800200C9A66");

    public static Guid FromShortId(ushort shortId)
    {
        return Guid.Parse($"0000{shortId:X4}-0000-1000-8000-00805F9B34FB");
    }
}
