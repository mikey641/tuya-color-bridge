'use strict';
// Frida agent injected into Smart Life (com.tuya.smartlife).
// Exposes RPC so the host can drive the app's OWN publishDps channel —
// the only path that accepts colour_data (DP 11) for these BLE-mesh bulbs.

var pending = {};
var Sdk, IRC, CB, devCache;

function ensureInit() {
  if (Sdk) return;
  Sdk = Java.use('com.thingclips.smart.home.sdk.ThingHomeSdk');
  IRC = Java.use('com.thingclips.smart.sdk.api.IResultCallback');
  devCache = {};
  // Unique class name per load so re-attach never collides with a stale class.
  var suffix = Math.floor(Math.random() * 1e9);
  CB = Java.registerClass({
    name: 'com.fridabridge.RC' + suffix,
    implements: [IRC],
    methods: {
      onSuccess: function () {
        var p = pending[this.hashCode()];
        if (p) { delete pending[this.hashCode()]; p.resolve('ok'); }
      },
      onError: function (code, err) {
        var p = pending[this.hashCode()];
        if (p) { delete pending[this.hashCode()]; p.reject(new Error((code || '') + ': ' + (err || ''))); }
      }
    }
  });
}

function getDev(devId) {
  if (!devCache[devId]) devCache[devId] = Sdk.newDeviceInstance(devId);
  return devCache[devId];
}

function publish(devId, dps) {
  return new Promise(function (resolve, reject) {
    Java.perform(function () {
      try {
        ensureInit();
        var cb = CB.$new();
        pending[cb.hashCode()] = { resolve: resolve, reject: reject };
        getDev(devId).publishDps(dps, cb);
        setTimeout(function () {
          if (pending[cb.hashCode()]) { delete pending[cb.hashCode()]; reject(new Error('timeout')); }
        }, 8000);
      } catch (e) { reject(e); }
    });
  });
}

function hex(n, width) {
  n = Math.max(0, Math.min(parseInt(n, 10) || 0, width === 4 ? 0xffff : 0xff));
  var s = n.toString(16);
  while (s.length < width) s = '0' + s;
  return s;
}

// h:0-360, s:0-100, v:0-100  ->  HHHHSSVV  (the captured DP 11 format)
function colourHex(h, s, v) { return hex(h, 4) + hex(s, 2) + hex(v, 2); }

rpc.exports = {
  ping: function () { return 'pong'; },
  // raw DP json passthrough, e.g. '{"11":"00006464"}'
  raw: function (devId, dps) { return publish(devId, dps); },
  // set colour: power on + colour mode + colour_data
  color: function (devId, h, s, v) {
    return publish(devId, '{"1":true,"2":"colour","11":"' + colourHex(h, s, v) + '"}');
  },
  power: function (devId, on) {
    return publish(devId, '{"1":' + (on ? 'true' : 'false') + '}');
  }
};
