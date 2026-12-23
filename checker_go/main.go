package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	httpProbeURL  = "http://connectivitycheck.gstatic.com/generate_204"
	httpExitIPURL = "http://checkip.amazonaws.com/"
	cfTraceHTTPS  = "https://1.1.1.1/cdn-cgi/trace"
	maxBodyBytes  = 64 * 1024
)

var proxyLeakHeaders = []string{
	"x-forwarded-for",
	"via",
	"forwarded",
	"client-ip",
	"x-real-ip",
	"proxy-connection",
	"x-proxy-id",
	"x-originating-ip",
}

type Result struct {
	Proxy     string  `json:"proxy"`
	Alive     bool    `json:"alive"`
	Anonymity string  `json:"anonymity"`
	LatencyMS float64 `json:"latency_ms"`
	ExitIP    string  `json:"exit_ip"`
	HTTPSOk   bool    `json:"https_ok"`
}

type echoResp struct {
	IP      string            `json:"ip"`
	Headers map[string]string `json:"headers"`
}

type config struct {
	concurrency    int
	connectTimeout time.Duration
	totalTimeout   time.Duration
	socksTimeout   time.Duration
	ownIP          string
	echoURL        string
}

func validIP(s string) string {
	v := strings.TrimSpace(s)
	if v == "" || len(v) > 45 {
		return ""
	}
	if ip := net.ParseIP(v); ip != nil {
		return ip.String()
	}
	return ""
}

func parseCFTrace(body string) string {
	for _, line := range strings.Split(body, "\n") {
		if strings.HasPrefix(line, "ip=") {
			return validIP(strings.TrimPrefix(line, "ip="))
		}
	}
	return ""
}

func dialSOCKS4(ctx context.Context, proxyAddr, user, targetAddr string, timeout time.Duration) (net.Conn, error) {
	host, portStr, err := net.SplitHostPort(targetAddr)
	if err != nil {
		return nil, err
	}
	port, err := strconv.Atoi(portStr)
	if err != nil || port <= 0 || port > 65535 {
		return nil, errors.New("invalid target port")
	}

	d := net.Dialer{Timeout: timeout}
	conn, err := d.DialContext(ctx, "tcp", proxyAddr)
	if err != nil {
		return nil, err
	}
	_ = conn.SetDeadline(time.Now().Add(timeout))

	ip := net.ParseIP(host).To4()
	req := make([]byte, 0, 16+len(user)+len(host))
	req = append(req, 0x04, 0x01, byte(port>>8), byte(port&0xff))
	if ip != nil {
		req = append(req, ip...)
		req = append(req, user...)
		req = append(req, 0x00)
	} else {
		// SOCKS4a
		req = append(req, 0x00, 0x00, 0x00, 0x01)
		req = append(req, user...)
		req = append(req, 0x00)
		req = append(req, host...)
		req = append(req, 0x00)
	}
	if _, err := conn.Write(req); err != nil {
		_ = conn.Close()
		return nil, err
	}

	resp := make([]byte, 8)
	if _, err := io.ReadFull(conn, resp); err != nil {
		_ = conn.Close()
		return nil, err
	}
	if resp[1] != 0x5a {
		_ = conn.Close()
		return nil, fmt.Errorf("socks4 rejected: 0x%02x", resp[1])
	}
	_ = conn.SetDeadline(time.Time{})
	return conn, nil
}

func dialSOCKS5(ctx context.Context, proxyAddr, user, pass, targetAddr string, timeout time.Duration) (net.Conn, error) {
	host, portStr, err := net.SplitHostPort(targetAddr)
	if err != nil {
		return nil, err
	}
	port, err := strconv.Atoi(portStr)
	if err != nil || port <= 0 || port > 65535 {
		return nil, errors.New("invalid target port")
	}

	d := net.Dialer{Timeout: timeout}
	conn, err := d.DialContext(ctx, "tcp", proxyAddr)
	if err != nil {
		return nil, err
	}
	_ = conn.SetDeadline(time.Now().Add(timeout))

	hasAuth := user != "" || pass != ""
	if hasAuth {
		_, err = conn.Write([]byte{0x05, 0x02, 0x00, 0x02})
	} else {
		_, err = conn.Write([]byte{0x05, 0x01, 0x00})
	}
	if err != nil {
		_ = conn.Close()
		return nil, err
	}

	method := make([]byte, 2)
	if _, err := io.ReadFull(conn, method); err != nil || method[0] != 0x05 {
		_ = conn.Close()
		return nil, errors.New("invalid socks5 greeting")
	}

	switch method[1] {
	case 0x00:
		// No auth
	case 0x02:
		if len(user) > 255 || len(pass) > 255 {
			_ = conn.Close()
			return nil, errors.New("socks5 credentials too long")
		}
		auth := make([]byte, 0, 3+len(user)+len(pass))
		auth = append(auth, 0x01, byte(len(user)))
		auth = append(auth, user...)
		auth = append(auth, byte(len(pass)))
		auth = append(auth, pass...)
		if _, err := conn.Write(auth); err != nil {
			_ = conn.Close()
			return nil, err
		}
		authResp := make([]byte, 2)
		if _, err := io.ReadFull(conn, authResp); err != nil || authResp[1] != 0x00 {
			_ = conn.Close()
			return nil, errors.New("socks5 auth failed")
		}
	default:
		_ = conn.Close()
		return nil, errors.New("socks5 no acceptable auth method")
	}

	req := make([]byte, 0, 22+len(host))
	req = append(req, 0x05, 0x01, 0x00)
	if ip := net.ParseIP(host); ip != nil {
		if ip4 := ip.To4(); ip4 != nil {
			req = append(req, 0x01)
			req = append(req, ip4...)
		} else {
			req = append(req, 0x04)
			req = append(req, ip.To16()...)
		}
	} else {
		if len(host) > 255 {
			_ = conn.Close()
			return nil, errors.New("domain too long")
		}
		req = append(req, 0x03, byte(len(host)))
		req = append(req, host...)
	}
	portBuf := make([]byte, 2)
	binary.BigEndian.PutUint16(portBuf, uint16(port))
	req = append(req, portBuf...)

	if _, err := conn.Write(req); err != nil {
		_ = conn.Close()
		return nil, err
	}

	hdr := make([]byte, 4)
	if _, err := io.ReadFull(conn, hdr); err != nil || hdr[1] != 0x00 {
		_ = conn.Close()
		return nil, errors.New("socks5 connect failed")
	}

	// Drain bound address
	var skip int
	switch hdr[3] {
	case 0x01:
		skip = 4 + 2
	case 0x04:
		skip = 16 + 2
	case 0x03:
		lb := make([]byte, 1)
		if _, err := io.ReadFull(conn, lb); err != nil {
			_ = conn.Close()
			return nil, err
		}
		skip = int(lb[0]) + 2
	default:
		_ = conn.Close()
		return nil, errors.New("invalid socks5 atyp")
	}
	if _, err := io.CopyN(io.Discard, conn, int64(skip)); err != nil {
		_ = conn.Close()
		return nil, err
	}
	_ = conn.SetDeadline(time.Time{})
	return conn, nil
}

func makeClient(rawProxy string, cfg config) (*http.Client, *http.Transport, time.Duration, error) {
	pStr := strings.TrimSpace(rawProxy)
	if pStr == "" {
		return nil, nil, 0, errors.New("empty proxy")
	}
	if !strings.Contains(pStr, "://") {
		pStr = "http://" + pStr
	}
	u, err := url.Parse(pStr)
	if err != nil || u.Host == "" {
		return nil, nil, 0, errors.New("invalid proxy url")
	}

	scheme := strings.ToLower(u.Scheme)
	isSocks := scheme == "socks4" || scheme == "socks5"
	total := cfg.totalTimeout
	dialTO := cfg.connectTimeout
	if isSocks {
		total = cfg.socksTimeout
		if dialTO < 3*time.Second {
			dialTO = 3 * time.Second
		}
	}

	tr := &http.Transport{
		DisableKeepAlives:     true,
		MaxIdleConns:          1,
		TLSHandshakeTimeout:   dialTO,
		ResponseHeaderTimeout: total,
		TLSClientConfig:       &tls.Config{MinVersion: tls.VersionTLS12},
	}

	user := ""
	pass := ""
	if u.User != nil {
		user = u.User.Username()
		pass, _ = u.User.Password()
	}

	switch scheme {
	case "http", "https":
		uCopy := *u
		uCopy.Scheme = "http"
		tr.Proxy = http.ProxyURL(&uCopy)
		tr.DialContext = (&net.Dialer{Timeout: dialTO}).DialContext
	case "socks4":
		proxyAddr := u.Host
		tr.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
			return dialSOCKS4(ctx, proxyAddr, user, addr, dialTO)
		}
	case "socks5":
		proxyAddr := u.Host
		tr.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
			return dialSOCKS5(ctx, proxyAddr, user, pass, addr, dialTO)
		}
	default:
		return nil, nil, 0, errors.New("unsupported scheme")
	}

	client := &http.Client{
		Transport: tr,
		Timeout:   total,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	return client, tr, total, nil
}

func doGet(client *http.Client, target string, timeout time.Duration) (int, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return 0, "", err
	}
	resp, err := client.Do(req)
	if err != nil {
		return 0, "", err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, maxBodyBytes))
	return resp.StatusCode, string(body), nil
}

func probeEcho(client *http.Client, echoURL, ownIP string, timeout time.Duration) (string, string, bool) {
	// Try configured URL verbatim first (respects Always-Use-HTTPS), then plain HTTP fallback.
	candidates := []string{echoURL}
	if strings.HasPrefix(strings.ToLower(echoURL), "https://") {
		candidates = append(candidates, "http://"+echoURL[8:])
	}
	for _, target := range candidates {
		status, body, err := doGet(client, target, timeout)
		if err != nil || status != http.StatusOK {
			continue
		}
		var er echoResp
		if err := json.Unmarshal([]byte(body), &er); err != nil {
			continue
		}
		exitIP := validIP(er.IP)
		if exitIP == "" {
			continue
		}
		if ownIP != "" && exitIP == ownIP {
			return "transparent", exitIP, true
		}
		lowerHdrs := make(map[string]string, len(er.Headers))
		for k, v := range er.Headers {
			lowerHdrs[strings.ToLower(k)] = v
		}
		for _, hk := range proxyLeakHeaders {
			hv := strings.TrimSpace(lowerHdrs[hk])
			if hv == "" {
				continue
			}
			// Cloudflare Workers inject x-real-ip == cf-connecting-ip on every request
			if hk == "x-real-ip" && hv == exitIP {
				continue
			}
			if ownIP != "" && strings.Contains(hv, ownIP) {
				return "transparent", exitIP, true
			}
			return "anonymous", exitIP, true
		}
		return "elite", exitIP, true
	}
	return "", "", false
}

func checkOne(proxy string, cfg config) Result {
	res := Result{Proxy: proxy, Anonymity: "unknown"}
	client, tr, total, err := makeClient(proxy, cfg)
	if err != nil {
		return res
	}
	defer tr.CloseIdleConnections()

	// 1. Fast HTTP liveness check
	t0 := time.Now()
	status, _, err := doGet(client, httpProbeURL, total)
	if err != nil || (status != http.StatusOK && status != http.StatusNoContent) {
		return res
	}
	lat1 := float64(time.Since(t0).Microseconds()) / 1000.0
	res.Alive = true

	// 2. Strict TLS-verified HTTPS CONNECT + exit IP
	t1 := time.Now()
	st2, body2, err2 := doGet(client, cfTraceHTTPS, total)
	if err2 == nil && st2 == http.StatusOK {
		if exitIP := parseCFTrace(body2); exitIP != "" {
			res.ExitIP = exitIP
			if cfg.ownIP != "" && exitIP == cfg.ownIP {
				res.Anonymity = "transparent"
				res.LatencyMS = round1(lat1)
				return res
			}
			lat2 := float64(time.Since(t1).Microseconds()) / 1000.0
			res.HTTPSOk = true
			res.Anonymity = "elite"
			res.LatencyMS = round1((lat1 + lat2) / 2.0)
			return res
		}
	}

	// 3. Optional ECHO_URL true L1/L2/L3 header anonymity check (HTTP-only proxies)
	if cfg.echoURL != "" {
		if anon, eip, ok := probeEcho(client, cfg.echoURL, cfg.ownIP, total); ok {
			res.Anonymity = anon
			res.ExitIP = eip
			res.LatencyMS = round1(lat1 * 1.25)
			return res
		}
	}

	// 4. HTTP-only exit IP check (strict IP parsing)
	st3, body3, err3 := doGet(client, httpExitIPURL, total)
	if err3 == nil && st3 == http.StatusOK {
		if eip := validIP(body3); eip != "" {
			res.ExitIP = eip
			if cfg.ownIP != "" && eip == cfg.ownIP {
				res.Anonymity = "transparent"
				res.LatencyMS = round1(lat1)
				return res
			}
			res.Anonymity = "http-only"
			res.LatencyMS = round1(lat1 * 1.35)
			return res
		}
	}

	res.Anonymity = "unverified"
	res.LatencyMS = round1(lat1 * 1.35)
	return res
}

func round1(v float64) float64 {
	return float64(int(v*10+0.5)) / 10.0
}

func main() {
	conc := flag.Int("concurrency", 200, "number of concurrent checker goroutines")
	connMS := flag.Int("connect-timeout", 2000, "TCP/TLS connect timeout in ms")
	totalMS := flag.Int("total-timeout", 3500, "HTTP total timeout in ms")
	socksMS := flag.Int("socks-timeout", 4800, "SOCKS total timeout in ms")
	ownIP := flag.String("own-ip", "", "public IP of host for transparent detection")
	echoURL := flag.String("echo-url", "", "optional Cloudflare Worker echo endpoint URL")
	flag.Parse()

	if *conc < 1 {
		*conc = 1
	}
	cfg := config{
		concurrency:    *conc,
		connectTimeout: time.Duration(*connMS) * time.Millisecond,
		totalTimeout:   time.Duration(*totalMS) * time.Millisecond,
		socksTimeout:   time.Duration(*socksMS) * time.Millisecond,
		ownIP:          validIP(*ownIP),
		echoURL:        strings.TrimSpace(*echoURL),
	}

	jobs := make(chan string, cfg.concurrency*2)
	var outMu sync.Mutex
	out := bufio.NewWriterSize(os.Stdout, 64*1024)
	enc := json.NewEncoder(out)

	var wg sync.WaitGroup
	for i := 0; i < cfg.concurrency; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for p := range jobs {
				r := checkOne(p, cfg)
				outMu.Lock()
				_ = enc.Encode(r)
				_ = out.Flush()
				outMu.Unlock()
			}
		}()
	}

	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 64*1024), 1024*1024)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line != "" {
			jobs <- line
		}
	}
	close(jobs)
	wg.Wait()
}
