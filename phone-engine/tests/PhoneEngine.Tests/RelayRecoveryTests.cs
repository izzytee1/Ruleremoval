using System.Net.WebSockets;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

public sealed class RelayRecoveryTests
{
    [Fact]
    public async Task StalledWriteAbortsOldSocketAndReleasesItsGate()
    {
        using var socket = new TestSocket(stall: true);
        using var gate = new SemaphoreSlim(1, 1);
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() =>
            RelayClient.SendFrameAsync(socket, gate, new byte[] { 1 }, TimeSpan.FromMilliseconds(100), CancellationToken.None))
            .WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(WebSocketState.Aborted, socket.State);
        Assert.Equal(1, gate.CurrentCount);
        Assert.Equal(1, socket.SendCount);
    }

    [Fact]
    public async Task BlockedOldGateCannotBlockReplacementConnection()
    {
        using var oldSocket = new TestSocket();
        using var oldGate = new SemaphoreSlim(0, 1);
        using var newSocket = new TestSocket();
        using var newGate = new SemaphoreSlim(1, 1);
        var oldWrite = RelayClient.SendFrameAsync(oldSocket, oldGate, new byte[] { 1 },
            TimeSpan.FromMilliseconds(100), CancellationToken.None);
        await RelayClient.SendFrameAsync(newSocket, newGate, new byte[] { 2 },
            TimeSpan.FromSeconds(2), CancellationToken.None);
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => oldWrite)
            .WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(0, oldSocket.SendCount);
        Assert.Equal(WebSocketState.Aborted, oldSocket.State);
        Assert.Equal(0, oldGate.CurrentCount);
        Assert.Equal(WebSocketState.Open, newSocket.State);
        Assert.Equal(1, newSocket.SendCount);
        Assert.Equal(1, newGate.CurrentCount);
    }

    [Fact]
    public async Task CancelledConnectionNeverWritesItsLateReply()
    {
        using var socket = new TestSocket();
        using var gate = new SemaphoreSlim(1, 1);
        using var cancelled = new CancellationTokenSource();
        cancelled.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() =>
            RelayClient.SendFrameAsync(socket, gate, new byte[] { 1 }, TimeSpan.FromSeconds(2), cancelled.Token));
        Assert.Equal(0, socket.SendCount);
        Assert.Equal(1, gate.CurrentCount);
    }

    private sealed class TestSocket(bool stall = false) : WebSocket
    {
        private WebSocketState _state = WebSocketState.Open;
        public int SendCount { get; private set; }
        public override WebSocketCloseStatus? CloseStatus => null;
        public override string? CloseStatusDescription => null;
        public override string? SubProtocol => null;
        public override WebSocketState State => _state;
        public override void Abort() => _state = WebSocketState.Aborted;
        public override void Dispose() => _state = WebSocketState.Closed;
        public override Task CloseAsync(WebSocketCloseStatus closeStatus, string? statusDescription, CancellationToken cancellationToken)
            => throw new NotSupportedException();
        public override Task CloseOutputAsync(WebSocketCloseStatus closeStatus, string? statusDescription, CancellationToken cancellationToken)
            => throw new NotSupportedException();
        public override Task<WebSocketReceiveResult> ReceiveAsync(ArraySegment<byte> buffer, CancellationToken cancellationToken)
            => throw new NotSupportedException();
        public override Task SendAsync(ArraySegment<byte> buffer, WebSocketMessageType messageType, bool endOfMessage, CancellationToken cancellationToken)
        {
            cancellationToken.ThrowIfCancellationRequested();
            SendCount++;
            return stall ? Task.Delay(Timeout.Infinite, cancellationToken) : Task.CompletedTask;
        }
    }
}
