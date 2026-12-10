// Minimal, FUNCTIONAL stand-in for the Unity 2.0.5.0 `System` assembly's
// System.Net.* surface, enough for the ORIGINAL SocketAPI/SocketInstance
// (socket(), connect(), send/recv/Poll/Available via libc). Everything else
// that Mono needs from System.dll lives in the modern BCL, so this tiny
// facade is the ONLY piece that has to masquerade as `System, 2.0.5.0`.
using System;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyVersion("2.0.5.0")]
[assembly: AssemblyFileVersion("2.0.5.0")]

namespace System.Net
{
    public class IPAddress
    {
        internal byte[] _bytes = new byte[4];

        public static IPAddress Parse(string ipString)
        {
            var a = new IPAddress();
            string[] parts = ipString.Split('.');
            for (int i = 0; i < 4 && i < parts.Length; i++)
            {
                byte v = 0;
                byte.TryParse(parts[i], out v);
                a._bytes[i] = v;
            }
            return a;
        }
    }

    public class EndPoint
    {
    }

    public class IPEndPoint : EndPoint
    {
        internal IPAddress _address;
        internal int _port;

        public IPEndPoint(IPAddress address, int port)
        {
            _address = address;
            _port = port;
        }
    }

    public class IPHostEntry
    {
        private IPAddress[] _addressList;
        public IPAddress[] AddressList
        {
            get { return _addressList; }
            set { _addressList = value; }
        }
    }

    public static class Dns
    {
        public static IPHostEntry GetHostEntry(string hostNameOrAddress)
        {
            var e = new IPHostEntry();
            e.AddressList = new IPAddress[] { IPAddress.Parse(hostNameOrAddress) };
            return e;
        }
    }
}

namespace System.Net.Sockets
{
    public enum AddressFamily { Unknown = -1, Unspecified = 0, InterNetwork = 2, InterNetworkV6 = 23 }
    public enum SocketType { Stream = 1, Dgram = 2, Raw = 3 }
    public enum ProtocolType { IP = 0, Tcp = 6, Udp = 17 }
    public enum SocketFlags { None = 0 }
    public enum SocketShutdown { Receive = 0, Send = 1, Both = 2 }
    public enum SelectMode { SelectRead = 0, SelectWrite = 1, SelectError = 2 }

    public class Socket
    {
        private int _fd = -1;
        private const int MSG_PEEK = 2;
        private const int MSG_DONTWAIT = 0x40;
        private const int FIONREAD = 0x541B;

        [DllImport("libc", EntryPoint = "socket")]
        private static extern int libc_socket(int domain, int type, int proto);
        [DllImport("libc", EntryPoint = "connect")]
        private static extern int libc_connect(int fd, byte[] addr, int addrlen);
        [DllImport("libc", EntryPoint = "send")]
        private static extern int libc_send(int fd, byte[] buf, int len, int flags);
        [DllImport("libc", EntryPoint = "recv")]
        private static extern int libc_recv(int fd, byte[] buf, int len, int flags);
        [DllImport("libc", EntryPoint = "shutdown")]
        private static extern int libc_shutdown(int fd, int how);
        [DllImport("libc", EntryPoint = "close")]
        private static extern int libc_close(int fd);
        [DllImport("libc", EntryPoint = "ioctl")]
        private static extern int libc_ioctl(int fd, int request, out int arg);

        public Socket(AddressFamily family, SocketType type, ProtocolType proto)
        {
            int domain = family == AddressFamily.InterNetworkV6 ? 10 : 2;  // AF_INET6 / AF_INET
            int stype = (int)type >= 1 && (int)type <= 3 ? (int)type : 1;  // SOCK_STREAM etc
            int ptype = (int)proto == 17 ? 17 : 6;                          // IPPROTO_TCP/UDP
            _fd = libc_socket(domain, stype, ptype);
        }

        public void Connect(EndPoint remoteEP)
        {
            var ep = remoteEP as IPEndPoint;
            if (ep == null) throw new Exception("remoteEP is not IPEndPoint");
            byte[] addr = new byte[16];
            addr[0] = 2; addr[1] = 0;                      // AF_INET (big endian)
            ushort port = (ushort)ep._port;
            addr[2] = (byte)((port >> 8) & 0xff);
            addr[3] = (byte)(port & 0xff);
            if (ep._address != null && ep._address._bytes != null)
                Array.Copy(ep._address._bytes, 0, addr, 4, 4);
            int r = libc_connect(_fd, addr, 16);
            if (r != 0)
            {
                libc_close(_fd);
                _fd = -1;
                throw new Exception("connect failed");
            }
        }

        public static Action<byte[], int> SendCapture;   // tests only; logs raw TX bytes

        public int Send(byte[] buffer, int size, SocketFlags socketFlags)
        {
            if (AtSim.SendCapture != null) AtSim.SendCapture(buffer, size);
            return libc_send(_fd, buffer, size, 0);
        }


        public int Receive(byte[] buffer, int size, SocketFlags socketFlags)
        {
            return libc_recv(_fd, buffer, size, 0);
        }

        public bool Poll(int microSeconds, SelectMode mode)
        {
            if (_fd < 0) return false;
            if (mode == SelectMode.SelectWrite) return true;   // connect()ed socket is writable
            byte[] one = new byte[1];
            int r = libc_recv(_fd, one, 1, MSG_PEEK | MSG_DONTWAIT);
            if (r > 0) return true;   // readable
            if (r == 0) return true;  // peer closed -> recv will report EOF
            return false;             // EAGAIN
        }

        public int Available
        {
            get
            {
                if (_fd < 0) return 0;
                int n = 0;
                libc_ioctl(_fd, FIONREAD, out n);
                return n;
            }
        }

        public bool Connected
        {
            get { return _fd >= 0; }
        }

        public void Shutdown(SocketShutdown how)
        {
            if (_fd >= 0) libc_shutdown(_fd, (int)how);
        }

        public void Close()
        {
            if (_fd >= 0)
            {
                libc_close(_fd);
                _fd = -1;
            }
        }
    }

    // Harness hook: fresh type name so SimClient can reach it via Type.GetType
    // without a compile-time reference to this facade.
    public static class AtSim
    {
        public static Action<byte[], int> SendCapture;
    }
}