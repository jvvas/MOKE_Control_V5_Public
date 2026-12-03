'''
 * (C) Copyright 07/2025
 *
 * Anfatec Instruments AG
 * Melanchthonstr. 28
 * 08606 Oelsnitz/i.V.
 * Germany
 * https://www.anfatec.de/
 *
 * Feel free to use it.
 *

 tested in python 3.12.7 64-bit

'''

try:
  from win32 import win32file
  import win32.lib.win32con as win32con
except ImportError:
  from . import win32file_ctypes as win32file
  win32con = win32file
import struct
import time
#import matplotlib.pyplot as plt
import winreg
import math
import ctypes
from collections import namedtuple
#from typing import List
from ctypes import *



SerNr = 'DEVICE_SERIAL'   # <--- change this


UsbLockin = True
LiaModel = 0      #usb
LIAVersion = 28   #USB Lockin


############################## REGISTRY ###############################

location = winreg.HKEY_LOCAL_MACHINE
SerStr = r'Software\\Anfatec\\Lockin\\'+str(SerNr)+'\\'

def ReadRegistryKey(value_name):
  try:
    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                         SerStr, 0, winreg.KEY_READ)           # open key
    # Wert lesen
    value, regtype = winreg.QueryValueEx(key, value_name) # read value

    if regtype == winreg.REG_BINARY:   # = double
        MyResult = struct.unpack('d', value)  # d= double .. # gubt immer ein tuple zurpck auch wenn nur 1 wert drin ist
        Result = float(MyResult[0])
    if regtype == winreg.REG_DWORD:   # int
      Result = value

    winreg.CloseKey(key)                                  # close key after read

    return Result

  except FileNotFoundError:
    print("Key or value not found!")
  except PermissionError:
    print("Permission denied!")


############################## IOCTL ###############################

FILE_DEVICE_UNKNOWN = 0x00000022
METHOD_BUFFERED = 0
FILE_ANY_ACCESS = 0x0000

def CTL_CODE(DeviceType, Access, Function_code, Method):
  Result = (DeviceType << 16 ) | (Access << 14) | (Function_code << 2) | (Method);
  return Result


IOCTL_SET_OSZI = CTL_CODE(FILE_DEVICE_UNKNOWN,
                          METHOD_BUFFERED,
                          0xF10,
                          FILE_ANY_ACCESS);

IOCTL_INIT_OSZI2 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                            METHOD_BUFFERED,
                            0xF13,
                            FILE_ANY_ACCESS);

IOCTL_GET_OSZI2 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                           METHOD_BUFFERED,
                           0xF14,
                           FILE_ANY_ACCESS);

IOCTL_SET_HARM_PHASE = CTL_CODE(FILE_DEVICE_UNKNOWN,
                                METHOD_BUFFERED,
                                0xF16,
                                FILE_ANY_ACCESS);

IOCTL_SET_CPORT = CTL_CODE(FILE_DEVICE_UNKNOWN,
                           METHOD_BUFFERED,
                           0xF11,
                           FILE_ANY_ACCESS);

IOCTL_SET_REF_AMPL = CTL_CODE(FILE_DEVICE_UNKNOWN,
                              METHOD_BUFFERED,
                              0xF12,
                              FILE_ANY_ACCESS);

IOCTL_SET_FILTER = CTL_CODE(FILE_DEVICE_UNKNOWN,
                            METHOD_BUFFERED,
                            0xF01,
                            FILE_ANY_ACCESS);

IOCTL_SET_CHANNEL32 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                               METHOD_BUFFERED,
                               0xF18,
                               FILE_ANY_ACCESS);

IOCTL_GET_CHANNEL = CTL_CODE(FILE_DEVICE_UNKNOWN,
                             METHOD_BUFFERED,
                             0xF0D,
                             FILE_ANY_ACCESS);

IOCTL_GET_STATUS = CTL_CODE(FILE_DEVICE_UNKNOWN,
                            METHOD_BUFFERED,
                            0xF02,
                            FILE_ANY_ACCESS);

IOCTL_GET_CHANNEL32 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                               METHOD_BUFFERED,
                               0xF17,
                               FILE_ANY_ACCESS);

IOCTL_INIT_OSZI2 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                            METHOD_BUFFERED,
                            0xF13,
                            FILE_ANY_ACCESS);

IOCTL_GET_OSZI2 = CTL_CODE(FILE_DEVICE_UNKNOWN,
                           METHOD_BUFFERED,
                           0xF14,
                           FILE_ANY_ACCESS);

IOCTL_SET_MYDSP = CTL_CODE(FILE_DEVICE_UNKNOWN,
                           METHOD_BUFFERED,
                           0xF19,
                           FILE_ANY_ACCESS);


######################## GLOBAL VARIABLES ########################

cport = 0x41
oldFreq = -1
oldAmpl = -1
oldHarmonic = -1
oldPllOn = -1
oldTimeConst = -1
oldGain = -1
oldRollOff = -1
oldAc = -1
oldInputMode = -1
oldSync = -1
oldChannelAUX0 = None
oldChannelAUX1 = None
oldMaxRangeAUX0 = None
oldMaxRangeAUX1 = None
#PID
oldInputAUX1 = -1
oldOffsetlAUX1 = None
oldKpAUX1 = None
oldTIAUX1 = None
oldTDAUX1 = None
oldInputAUX2 = -1
oldOffsetlAUX2 = None
oldKpAUX2 = None
oldTIAUX2 = None
oldTDAUX2 = None


PllOnIntern = 0
HarmonicIntern = 1
PhaseIntern = 0
FreqIntern = 1      # TODO
TimeIntern = 5      # 0.5 ms
RollOffIntern = 1   # 12db/Oct
SyncIntern = 1
DACornerFreq = 1

# Filter Coefficients:
TypeFilterCoeff = namedtuple('Filter', ['a20', 'b21', 'b22', 'a201', 'a0', 'b1', 'b2', 'a01'])
FilterCoeff6 = 21 * [0]
FilterCoeff12= 21 * [0]  # []
FilterCoeff24= 21 * [0]
TauArr = 21 * [0]

class LockIn(object):

  # PACKED RECORD
  class TDSPBuffer(ctypes.Structure):
    _pack_ = 1  # = 'packed' in Pascal
    _fields_ = [
        ("Addr", ctypes.c_int32),       # longint (32-bit signed int)
        ("Data", ctypes.c_uint32 * 16)  # Array[0..15] of cardinal (16 x 32-bit unsigned int)
    ]


  def __init__(self):
    self.data = []
    self.Err = 0      # for PID
    self.myplotarr = [[] for _ in range(5)]  # osc
    self.IntFreq = 39062.5   #osc
    self.OsziNeverUsed = -1

    print('Init Lockin...')

    self.hDriver = win32file.CreateFile('\\\\.\\LockIn',  # fileName
                   win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                   0,                               # shareMode
                   None,                            # security attributes
                   win32con.OPEN_EXISTING,          # CreationDisposition (CREATE_NEW,CREATE_ALWAYS,OPEN_EXISTING,OPEN_ALWAYS,TRUNCATE_EXISTING)
                   win32con.FILE_ATTRIBUTE_NORMAL,  # flagsAndAttributes
                   0);

    self.FillFilterCoeffUSB() # call only once at beginning
    self.SetLockInHardGain (1);
    #self.SetLockInHarmPhase (HarmonicIntern, PllOnIntern, PhaseIntern);
    self.SetLockInFilter(TimeIntern, RollOffIntern, SyncIntern);

  def close(self):
    if getattr(self, 'hDriver', None) is not None:
      win32file.CloseHandle(self.hDriver)
      self.hDriver = None



  # // ----------------- Not exported frunctions -------------------- //

  def SetLockInHarmPhase(self, Harmonic, PllOn, Phase):
    if (Harmonic < 1):
      Harmonic = 1
    if (Harmonic > 15):
      Harmonic = 15

    PllLoc = 0         # // PLL=off default    Pll = 0/1/2 Off/On Ref=high/ On Ref=low
    if (PllOn == 1):
      PllLoc = 3       # PLL=on Ref=high
    if (PllOn == 2):
      PllLoc = 1       # PLL=on Ref=Low
    if (LIAVersion == 24):
      PllLoc = PllLoc & 1

    PllLoc = PllLoc * 65536;

    if (Phase < -10000):
      Phase = 0
    if (Phase > 10000):
      Phase = 0

    SWVer = ReadRegistryKey('SWVersion')

    AnaFreq = FreqIntern*Harmonic   # freq of interest
    if PhiScale is not None:
        Offset = AnaFreq*PhiScale       # FPGA +AD delay
    else:
        Offset = 0

    if (ADCornerFreq is not None and ADCornerFreq> 0):
      Offset = Offset+180/math.pi*math.atan(AnaFreq/ADCornerFreq)   # AD lowpass
    if (DACornerFreq > 0):
      Offset = Offset+180/math.pi*math.atan(AnaFreq/DACornerFreq)   # DA lowpass

    #Feb. 18
    if (SWVer is not None and  SWVer <= 1):
      IntPhase = round((Phase+Offset)/360*8192)     # 44m° phase-resolution
      if (IntPhase < 0x0):
        IntPhase = IntPhase + 0x2000
      if (IntPhase < 0x0):
        IntPhase = 0
      IntPhase = IntPhase & 0x1fff
      Phase = IntPhase*360/8192-Offset              # add Jun. 18
    else:
      #May 18 if SWVer>1 then begin
      IntPhase = round((Phase+Offset)/360*65536)    # 5m° phase-resolution
      if (IntPhase < 0x0):
        IntPhase = IntPhase+0x10000
      if (IntPhase < 0x0):
        IntPhase = 0
      IntPhase = IntPhase & 0xffff
      Phase = IntPhase*360/65536-Offset             # add Jun. 18

    #HarmPhase:=(Harmonic shl 28) + (PLLOn shl 16) + IntPhase; // Ver. 1.05
    HarmPhase = (Harmonic << 28) | PllLoc | IntPhase

    inbuf = struct.pack("i", HarmPhase)             # i = integer
    succ = win32file.DeviceIoControl(self.hDriver,       # handle device
                            IOCTL_SET_HARM_PHASE, # io control code
                            inbuf,                # in buffer
                            0,                    # out buffer (or size)
                            None)


  def SetLockInCPort (self, dataand, dataor):
    global cport
    cport = (cport & (~ dataand)) | dataor
    inbuf = struct.pack("l", cport)             # l = long  cport : dword;
    succ = win32file.DeviceIoControl(self.hDriver,       # handle device
                            IOCTL_SET_CPORT, # io control code
                            inbuf,                # in buffer
                            0,                    # out buffer (or size)
                            None)


  # only for USBLockin
  def SetCaptureFreq (self, Freq):
    #var Theta : integer;
    #    Quarz : real;
    Quarz = ReadRegistryKey('Quarz');
    if (Freq > 2000):
      Freq = 2000              # can be changed
    if (Freq < 25):
      Freq = 25                # can be changed
    if Quarz is None:
        Quarz = 50054
    Theta = round(65536.0/Quarz*65536.0*Freq)
    self.SetChannel32(3, Theta);    # Capture Generator



  def SetLockInFilter(self, Time, RollOff, Sync):
    if (RollOff == 3):  # Sync?
      #Aug. 18 if not USBLockin then exit;
      if (LIAVersion == 24):
        return
      #Aug. 18 if (Sync<1) then exit;
      #Aug. 18 if (Sync>255) then exit;
      if (Sync < 1):
        Sync = 1
      if (Sync > 255):
        Sync = 255
      SyncOn = True
      self.SetChannel32(16, Sync)
      self.SetCaptureFreq(FreqIntern/Sync)
      return

    if (UsbLockin == True) or (LIAVersion > 24):    # Switch Off default
      if (Time == 0):
        self.SetChannel32(16, 0x10000)    # high speed prefilter  M=1
      elif (Time >= 9):
        self.SetChannel32(16, 0x1000000)  # @>=10ms 39kHz
      else:                          # default filter sampling frequency 624 kHz
        self.SetChannel32(16, 0)          # in case sync was on
      SyncOn = False

    # sampling frequency 624 kHz creates artefacts (mixing with 39kHz!)
    # so stay with 39kHz
    if ((LIAVersion == 50) and (LiaModel > 2)):    # Switch Off default
      if (Time == 0):    # >0 may changed to your needs
        self.SetChannel32(16, 0x1010000)    # high speed prefilter  M=1
      else:
        self.SetChannel32(16, 0x1000000)    # 39kHz   M=2


    if (Time < 0):
      return
    if (Time > 13) and (not UsbLockin):
      return
    if (Time > 13+4):
      return

    if RollOff == 0:
        Filter = FilterCoeff6[Time]
    elif RollOff == 1:
        Filter = FilterCoeff12[Time]
    elif RollOff ==2:
        Filter = FilterCoeff24[Time]
    else:
        return

    Tau = TauArr[Time]
    if (UsbLockin == True):
      if (Tau > 0):
        Freq = 1/Tau
      else:
        Freq = 100   # capture Frequency 1 Value per Tau
      self.SetCaptureFreq(Freq)

    inbuf = struct.pack("l"*8, *Filter)             # Filter = 8 longs
    succ = win32file.DeviceIoControl(self.hDriver,      # handle device
                            IOCTL_SET_FILTER,  # io control code
                            inbuf,              # in buffer
                            0,                   # out buffer (or size)
                            None)


  # Channel 0=AUX1, 1=AUX2
  # DispChannel 0=In, 1= 0,  10=X, 11=Y, 12=R, 13=Phi
  def SetAUX (self, Channel, DispChannel, MaxRange):  # AUX Channel
    if not UsbLockin:
      return

    BaseAddr = 0x40    # default Channel 0
    if (Channel == 1):
      BaseAddr = 0x50

    # Source 10=X, 11=Y, 12=R, 13=Phi
    self.SetChannel32(BaseAddr+0, DispChannel);

    Offset = 0
    if (DispChannel == 1):
      #dOffs = MaxRange/10*(int64(1) << 30)
      dOffs = MaxRange/10*(1 << 30)
      if (dOffs > +2e9):
        dOffs = 2e9
      if (dOffs < -2e9):
        dOffs = -2e9
      Offset = round(dOffs)
      MaxRange = 1 # take care for div 0
    self.SetChannel32(BaseAddr+8, (-Offset))
    #Out Max
    self.SetChannel32(BaseAddr+7, (-1073740000) >> 1)


    # Gain
    Scale = 1   # default
    try:
      if (DispChannel == 1):
        Scale = 1      # just Offset, no Scale
      if (DispChannel == 10) or (DispChannel == 11):    # X & Y
        if (MaxRange != 0):
          Scale = 1/MaxRange * HardGain *(1 << 30);     # x & Y
      if (DispChannel == 12):  # R
        if (MaxRange != 0):
          Scale = 1/MaxRange * HardGain * (1 << 30) /1.646760258*2
      if (DispChannel == 13):
        Scale = 1    #Phi
    except:
      print('Math Errorin Scaleing for AuxOut.')


    try:
      if (Channel == 0):
        Scale = Scale * ReadRegistryKey('AUXOutScale0')
      if (Channel == 1):
        Scale = Scale * ReadRegistryKey('AUXOutScale1')
    except:
      print('Failed  to get Scale Factor for AuxOut.')


    Shift = 0
    while (Scale > 2):
      Scale = Scale/4
      Shift += 1
     # if Shift>6 then break;

    Shift = Shift | (1 << 18)   # subtract 1 from Shift each time
    self.SetChannel32(BaseAddr+1, Shift )   #Shift   8^X    x<=6

    Scale = Scale*(1 << 30);
    if (Scale >  2147.483e6):
      Scale = 2147.483e6
    if (Scale < -2147.483e6):
      Scale =-2147.483e6

    q0 = round(Scale)
    q1 = 0
    q2 = 0
    p1 = 0
    p2 = 0

    self.SetChannel32(BaseAddr+2, q0)
    self.SetChannel32(BaseAddr+3, q1)
    self.SetChannel32(BaseAddr+4, q2)
    self.SetChannel32(BaseAddr+5, -p1)
    self.SetChannel32(BaseAddr+6, -p2)


  # ------------------------- Exported Functions -------------------------- #

  def SetLockInPhase(self, Phase):
    global PhaseIntern

    PhaseIntern = Phase
    self.SetLockInHarmPhase (HarmonicIntern, PllOnIntern, PhaseIntern)
    Result = PhaseIntern
    return Result


  def SetLockInHarm(self, Harmonic):
    global HarmonicIntern
    global oldHarmonic

    if (Harmonic == oldHarmonic):
      Result = Harmonic
      return Result
    else:
      oldHarmonic = Harmonic

    HarmonicIntern = Harmonic
    self.SetLockInHarmPhase (HarmonicIntern, PllOnIntern, PhaseIntern);
    Result = HarmonicIntern
    return Result


  # Pll = 0/1/2 Off/On Ref=high/ On Ref=low
  # LIA 24 has no Ref level shift
  def SetLockInPllOn(self, PllOn):
    global PllOnIntern
    global oldPllOn

    if (PllOn == oldPllOn):
      Result = PllOn
      return Result
    else:
      oldPllOn = PllOn

    PllOnIntern = PllOn
    self.SetLockInHarmPhase(HarmonicIntern, PllOnIntern, PhaseIntern)
    Result = PllOnIntern

    if (PllOn == 0):    # Pll off so set Freq next time
      oldFreq = -1

    return Result


  def SetLockInFreq(self, freq):
    global oldFreq    # needed to change value
    global FreqIntern

    if (PllOnIntern == 0):     # pll off

      if (freq == oldFreq):
        Result = freq
        return
      else:
        oldFreq = freq

      if (freq < 0):
        freq = 0
      if (freq > 2e6):
        freq = 2E6

      Quarz = ReadRegistryKey('Quarz')
      deltaphase = round(65536.0*65536.0/Quarz*freq)
      #deltaphase dword = 32 bit
      #DeviceIOControl(hDriver,IOCTL_SET_OSZI, @deltaphase, 4 ,NIL,0 ,nbitreturn, NIL);
      inbuf = struct.pack("l", deltaphase)         # l = long
      succ = win32file.DeviceIoControl(self.hDriver,    # handle device
                            IOCTL_SET_OSZI,      # io control code
                            inbuf,               # in buffer
                            0,                   # out buffer (or size)
                            None)
      Result = Quarz*deltaphase/65536.0/65536.0;
      FreqIntern = freq
      self.SetLockInHarmPhase(HarmonicIntern, PllOnIntern, PhaseIntern)
    else:  # new 1.06
      Result = GetPllFreq()
    return Result


  def SetLockInAmpl(self, Ampl):
    global oldAmpl
    global cport
    global DACornerFreq

    if (Ampl == oldAmpl):
      Result = Ampl
      return Result
    else:
      oldAmpl = Ampl

    # June 12
    Mask = 0x7ff  # Default for LIA24
    if UsbLockin or (LIAVersion>24):
      Mask = 0xffff # for USB

    if (Ampl < 0):
      Ampl = 0
    if (Ampl > 100):
      Ampl = 100   # keep Range with Sense

    cport = (cport & (~ 0x30)) | 0x30;   # /100
    Scale = ReadRegistryKey('DAScale3')
    DACornerFreq = ReadRegistryKey('LPDA3')
    Corr = 1    # corr<>1 is better, but resolution is too bad
    IntAmpl = round(Ampl * Scale * Corr)
    if (IntAmpl > Mask):   # Range wrong
      cport = (cport & (~ 0x30)) | 0x10;  # /10
      Scale = ReadRegistryKey('DAScale2')
      DACornerFreq = ReadRegistryKey('LPDA2')
      Corr = 1
      IntAmpl = round(Ampl * Scale * Corr)
    if (IntAmpl > Mask):
      #cport = (cport and (not 0x30)) or 0x20;  # /10
      cport = (cport & (~ 0x30)) | 0x20;  # /10
      Scale = ReadRegistryKey('DAScale1')
      DACornerFreq = ReadRegistryKey('LPDA1')
      Corr = 1
      IntAmpl = round(Ampl * Scale * Corr)
    if (IntAmpl > Mask):    # Range wrong
      #cport = (cport and (not 0x30));          # /1
      cport = (cport & (~ 0x30));
      Scale = ReadRegistryKey('DAScale0')
      DACornerFreq = ReadRegistryKey('LPDA0')
      Corr = 1
      IntAmpl = round(Ampl * Scale * Corr)
    if (IntAmpl > Mask):   # max. Ampl. reached
      IntAmpl = Mask

    inbuf = struct.pack("l", cport)                # l = long  cport : dword;
    succ = win32file.DeviceIoControl(self.hDriver, # handle device
                            IOCTL_SET_CPORT,       # io control code
                            inbuf,                 # in buffer
                            0,                     # out buffer (or size)
                            None)

    inbuf2 = struct.pack("l", IntAmpl)             # i = integer IntAmpl : integer;
    succ = win32file.DeviceIoControl(self.hDriver, # handle device
                            IOCTL_SET_REF_AMPL,    # io control code
                            inbuf2,                # in buffer
                            0,                     # out buffer (or size)
                            None)

    self.SetLockInHarmPhase(HarmonicIntern, PllOnIntern, PhaseIntern);

    try:
      Result = IntAmpl / Scale / Corr
    except:
      Result = 0

    return Result


  def SetLockInTimeConst(self, TimeConst):
    global oldTimeConst

    if (TimeConst == oldTimeConst):
      Result = TimeConst
      return Result
    else:
      oldTimeConst = TimeConst

    TimeIntern = TimeConst
    self.SetLockInFilter(TimeIntern, RollOffIntern, SyncIntern)  # Sync not used
    Result = TauArr[TimeIntern]
    return Result



  def SetLockInRollOff(self, RollOff):
    global oldRollOff, RollOffIntern

    if (RollOff == oldRollOff):
      Result = RollOff;
      return Result
    else:
      oldRollOff = RollOff

    RollOffIntern = RollOff
    self.SetLockInFilter(TimeIntern, RollOffIntern, SyncIntern)
    Result = RollOffIntern
    return Result



  def GetLockInChannel(self, Channel):
    #   AD Channel 0..7
    #   LockIn
    #      AD, slowAD    = 8, 9
    #      X, Y, R, Phi  = 11..14

    #   Name    IOPort  Text Channel
    #   ADC11    10      X     (10) -> 11
    #      12    11      Y     (11) -> 10
    #      13    12      R     12
    #      14    13      Phi   13
    #                  AngleStep  15  Freq from PLL
    if (Channel >= 0) and (Channel < 10):         # AUXin x 16 bit
      Ch = Channel    # Ch=8 In=ADC
      D = struct.pack("l", Ch)
      result = win32file.DeviceIoControl(self.hDriver,   # handle device
                            IOCTL_GET_CHANNEL32,    # io control code
                            D,                    # in buffer
                            4,                    # out buffer size
                            None)                 # overlapped
      Data = struct.unpack_from("l", result)
      Value = -Data[0] * HardGain * 0.3541;  # Jul. 18
      Result = Value

    else:      # slow channels
      Ch = 0;
      D = struct.pack("l", Ch)
      result = win32file.DeviceIoControl(self.hDriver,   # handle device
                            IOCTL_GET_CHANNEL,    # io control code
                            D,                    # in buffer
                            8,                    # out buffer size
                            None)                 # overlapped
      Data = struct.unpack_from("ll", result)
      Value = 0
      if (Channel == 11):       # X  !!!!!!! Apr. 08
        Value = Data[0] * HardGain;
      elif (Channel == 10):     # Y  !!!!!!! Apr. 08
        Value = Data[1] * HardGain;
      elif (Channel == 12):     # R
        Value = math.sqrt(1.0*Data[0]*Data[0]+1.0*Data[1]*Data[1])  * HardGain;
      elif (Channel == 13):
        Value = math.atan2(Data[0], Data[1]) * 57.2957795;  # *360/2/Pi
      Result = Value

    return Result


  def SetLockInHardGain(self, Gain):
    global oldGain
    global HardGain, ADCornerFreq, PhiScale

    if (Gain == oldGain):
      Result = Gain
      return Result
    else:
      oldGain = Gain

    if Gain == 1:

        Result = 1
        HardGain = ReadRegistryKey('ADScale0')
        self.SetLockInCPort (14, 14)
        ADCornerFreq = ReadRegistryKey('LPAD0')
        PhiScale = ReadRegistryKey('Phi0')
    elif Gain == 10 or Gain == 2:
        Result = 10
        HardGain = ReadRegistryKey('ADScale1')
        self.SetLockInCPort (14, 12)
        ADCornerFreq = ReadRegistryKey('LPAD1')
        PhiScale = ReadRegistryKey('Phi1')
    elif Gain == 100 or Gain == 3 :
        Result = 100
        HardGain = ReadRegistryKey('ADScale2')
        self.SetLockInCPort (14, 8)
        ADCornerFreq = ReadRegistryKey('LPAD2')
        PhiScale = ReadRegistryKey('Phi2')
    else: # default HardGain =1
        Result = 1
        HardGain = ReadRegistryKey('ADScale0')
        self.SetLockInCPort (14, 14)
        ADCornerFreq = ReadRegistryKey('LPAD0')
        PhiScale = ReadRegistryKey('Phi0')

    self.SetLockInHarmPhase (HarmonicIntern, PllOnIntern, PhaseIntern);
    '''
    //Nov. 13   1.0.7.3 TODO
    if oldChannelAUX0>=0 then
      SetAUX(0, oldChannelAUX0, oldMaxRangeAUX0);
    if oldChannelAUX1>=0 then
      SetAUX(1, oldChannelAUX1, oldMaxRangeAUX1);
    '''
    return Result

  def GetLockInStatus(self):
    Status = self.GetStatusLockIn()
    Result = Status
    return Result


  def GetStatusLockIn(self):
    Antwort = win32file.DeviceIoControl(self.hDriver,          # handle device
                          IOCTL_GET_STATUS,   # io control code
                          None,               # in buffer
                          4,                  # out buffer size (=longint)
                          None)
    Status = struct.unpack_from("l", Antwort)[0]

    if (len(Antwort) != 4):
      Status = 4       # device driver not responding Jan. 23

    #isUsbLockin = (Status & 0x10000)
    #Overload = (Status & 2)    # Check for Overload

    return Status



  def SetLockInCoupling(self, Ac):
    global oldAc

    if (Ac == oldAc):
      Result = Ac
      return Result
    else:
      oldAc = Ac

    Ac = Ac & 1 # 1 = ac , 0 = dc
    self.SetLockInCPort(128, 128 * Ac);
    Result = Ac
    return Result


  # only valid for devices with differential input
  def SetLockInInputConf (self,InputMode):
    global oldInputMode

    if (InputMode == oldInputMode):
      Result = InputMode
      return Result
    else:
      oldInputMode = InputMode

    InputMode = InputMode & 3   # 0=A   1= A-B
    self.SetLockInCPort(3 << 10, InputMode << 10);
    Result = InputMode;
    return Result


  ############################################################################



  # June 12
  def SetLockInTimeBase(self, TimeBase):
    Result = self.OsziInit(TimeBase)
    return Result


  # June 12
  def SetLockInSync(self, Sync):
    global oldSync

    if (oldSync == Sync):
      Result = Sync
      return Result
    else:
      oldSync = Sync

    SyncIntern = Sync
    self.SetLockInFilter(TimeIntern, RollOffIntern, SyncIntern)
    Result = SyncIntern
    return Result


  # Channel 0 or 1
  # Input
  def SetLockInAUX(self, Channel, Input, MaxRange):
    if not UsbLockin:
      return

    global oldChannelAUX0, oldChannelAUX1
    global oldMaxRangeAUX0, oldMaxRangeAUX1

    if (Channel == 0):
      if ((oldChannelAUX0 != Input) or (oldMaxRangeAUX0 != MaxRange)):
        if (Input < 0):
          return
        if (Input > 15):
          return
        self.SetAUX(0, Input, MaxRange)
        oldChannelAUX0 = Input
        oldMaxRangeAUX0 = MaxRange

    if (Channel == 1):
      if ((oldChannelAUX1 != Input) or (oldMaxRangeAUX1 != MaxRange)):
        if (Input < 0):
          return
        if (Input > 15):
          return
        self.SetAUX(1, Input, MaxRange)
        oldChannelAUX1 = Input
        oldMaxRangeAUX1 = MaxRange


  #May 18 procedure SetLockInPID (Channel0, Channel1: LongInt; t0, tD, tI, kP: Double); export; cdecl;
  def SetLockInPID(self, Channel, Input, Offset, Kp, Ti, Td):
    Result = True
    if not UsbLockin:
      return Result

    # AUX1
    if (Channel == 0):
      global oldInputAUX1, oldOffsetlAUX1, oldKpAUX1, oldTIAUX1, oldTDAUX1

      # something to change?
      if ((Input == oldInputAUX1) and (Offset == oldOffsetlAUX1) and
       (Kp == oldKpAUX1) and (Ti == oldTIAUX1) and (Td == oldTDAUX1)):
        return Result

      Result = self.SetPID_Analog(0, Input, Offset, Ti, Td, Kp)

      oldInputAUX1 = Input
      oldOffsetlAUX1 = Offset
      oldKpAUX1 = Kp
      oldTIAUX1 = Ti
      oldTDAUX1 = Td

    # AUX2
    if (Channel == 1):
      global oldInputAUX2, oldOffsetlAUX2, oldKpAUX2, oldTIAUX2, oldTDAUX2

      # something to change?
      if ((Input == oldInputAUX2) and (Offset == oldOffsetlAUX2) and
       (Kp == oldKpAUX2) and (Ti == oldTIAUX2) and (Td == oldTDAUX2)):
        return Result

      Result = self.SetPID_Analog(1, Input, Offset, Ti, Td, Kp)

      oldInputAUX2 = Input
      oldOffsetlAUX2 = Offset
      oldKpAUX2 = Kp
      oldTIAUX2 = Ti
      oldTDAUX2 = Td


  ####################### INOUT.PAS ###############################
  def GetChannel32(self, Addr):
    inbuf = struct.pack("l", Addr)
    outbuf = win32file.DeviceIoControl(self.hDriver, # handle device
                          IOCTL_GET_CHANNEL32,       # io control code
                          inbuf,                     # in buffer
                          4,                         # out buffer size
                          None)
    Answer = struct.unpack('l', outbuf)
    Result = Answer[0]    #because array
    return Result


  # June 12
  def SetChannel32(self, Addr, Cont):
    if (Addr > 255):
      return
    inbuf = struct.pack("ll", Addr, Cont)       # 2x DWORD
    win32file.DeviceIoControl(self.hDriver,      # handle device
                          IOCTL_SET_CHANNEL32,   # io control code
                          inbuf,                 # in buffer
                          0,                     # out buffer size
                          None)

  # not USB
  def FillFilterCoeff(self):
    TauArr[0] = 0.2e-3
    TauArr[1] = 0.5e-3
    TauArr[2] = 1e-3
    TauArr[3] = 2e-3
    TauArr[4] = 5e-3
    TauArr[5] = 10e-3
    TauArr[6] = 20e-3
    TauArr[7] = 50e-3
    TauArr[8] = 100e-3
    TauArr[9] = 200e-3
    TauArr[10]= 500e-3
    TauArr[11]= 1
    TauArr[12]= 2
    TauArr[13]= 5

    global FilterCoeff6, FilterCoeff12, FilterCoeff24
    FilterCoeff6 = [
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=1570650788, b1=480418279, b2=0, a01=1622451815),  # 0 = 0.2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=1494720256, b1=541144208, b2=0, a01=1530379570),  # 1 = 0.5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=787873039, b1=888830581, b2=0, a01=1008014873),   # 2 = 1 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=604666118, b1=987585520, b2=0, a01=611971627),    # 3 = 2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=375349815, b1=1039582117, b2=0, a01=390874908),   # 4 = 5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=270563010, b1=1056608896, b2=0, a01=271971270),   # 5 = 10 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=192199457, b1=1065140913, b2=0, a01=192199458),   # 6 = 20 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=126113563, b1=1070293156, b2=0, a01=117449035),   # 7 = 50 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=95277062, b1=1072016103, b2=0, a01=77793281),   # 8 = 100 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=70969170, b1=1072878617, b2=0, a01=52240231),   # 9 = 200 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=157913551, b1=1073396458, b2=0, a01=9393340),   # 10 = 500 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=29360128, b1=1073569127, b2=0, a01=25263104),   # 11 = 1 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=22020096, b1=1073655472, b2=0, a01=16842752),   # 12 = 2 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=12582912, b1=1073707282, b2=0, a01=11790336)   # 13 = 5 s
    ]


    FilterCoeff12 = [
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=1129480801, b1=1051361987, b2=355362360, a01=1436403683),  # 0 = 0.2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=834887854, b1=1462691794, b2=556165202, a01=860216075),  # 1 = 0.5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=340666991, b1=1884308634, b2=839355298, a01=362951556),  # 2 = 1 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=170203136, b1=2023086644, b2=956159594, a01=171966464),  # 3 = 2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=67108864, b1=2098399976, b2=1025755049, a01=70201408),  # 4 = 5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=33554432, b1=2123059951, b2=1049592784, a01=35156096),  # 5 = 10 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=16777216, b1=2135271309, b2=1061598542, a01=17678592),  # 6 = 20 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=6770094, b1=2142598657, b2=1068867920, a01=7033625),  # 7 = 50 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=3390929, b1=2145041149, b2=1071302099, a01=3513562),  # 8 = 100 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=1421312, b1=2146262398, b2=1072521268, a01=2097152),  # 9 = 200 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=606208, b1=2146995148, b2=1073253435, a01=786432),  # 10 = 500 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=336998, b1=2147239398, b2=1073497602, a01=356854),  # 11 = 1 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=170943, b1=2147361523, b2=1073619706, a01=175876),  # 12 = 2 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                    a0=65536, b1=2147434798, b2=1073692975, a01=65536)     # 13 = 5 s
    ]


    FilterCoeff24 = [
    TypeFilterCoeff(a20=1150322861, b21=997209670, b22=253523500, a201=1232330755,
                    a0=1409316113, b1=1195490604, b2=590523234, a01=1428615575),   # 0 = 0.2 ms
    TypeFilterCoeff(a20=671972213, b21=1486758082, b22=526063699, a201=722552291,
                    a0=739407943, b1=1735855164, b2=799007801, a01=795173001),     # 1 = 0.5 ms
    TypeFilterCoeff(a20=323597000, b21=1836258170, b22=788293384, a201=342127817,
                    a0=340032925, b1=1990345048, b2=944729429, a01=355263040),     # 2 = 1 ms
    TypeFilterCoeff(a20=167920578, b21=1991301858, b22=924131603, a201=168083473,
                    a0=163306666, b1=2075917611, b2=1009037273, a01=180457165),    # 3 = 2 ms
    TypeFilterCoeff(a20=67108864, b21=2084441904, b22=1011778732, a201=69033728,
                    a0=67487553, b1=2120272675, b2=1047628313, a01=69843448),      # 4 = 5 ms
    TypeFilterCoeff(a20=33554432, b21=2115767045, b22=1042298927, a201=35034368,
                    a0=33554432, b1=2134070015, b2=1060604280, a01=35339392),      # 5 = 10 ms
    TypeFilterCoeff(a20=17113088, b21=2131576324, b22=1057903437, a201=17301504,
                    a0=16777216, b1=2140825369, b2=1067152782, a01=17724672),      # 6 = 20 ms
    TypeFilterCoeff(a20=6291456, b21=2141108942, b22=1067378197, a201=7563264,
                    a0=6863098, b1=2144832059, b2=1071101333, a01=6945194),        # 7 = 50 ms
    TypeFilterCoeff(a20=2840576, b21=2144294331, b22=1070555281, a201=4194304,
                    a0=3351050, b1=2146159813, b2=1072420766, a01=3559220),        # 8 = 100 ms
    TypeFilterCoeff(a20=1700296, b21=2145888499, b22=1072147369, a201=1753052,
                    a0=1624153, b1=2146822221, b2=1073081091, a01=1835238),        # 9 = 200 ms
    TypeFilterCoeff(a20=606208, b21=2146845470, b22=1073103757, a201=786432,
                    a0=606208, b1=2147219195, b2=1073477482, a01=786432),          # 10 = 500 ms
    TypeFilterCoeff(a20=294912, b21=2147164540, b22=1073422743, a201=393216,
                    a0=336998, b1=2147351441, b2=1073609645, a01=356854),          # 11 = 1 s
    TypeFilterCoeff(a20=131072, b21=2147324089, b22=1073582272, a201=229376,
                    a0=168499, b1=2147417549, b2=1073675732, a01=178427),          # 12 = 2 s
    TypeFilterCoeff(a20=65536, b21=2147419823, b22=1073678000, a201=65536,
                    a0=65536, b1=2147457210, b2=1073715387, a01=65536)             # 13 = 5 s
    ]


  def FillFilterCoeffUSB(self):
    TauArr[0] = 10e-6
    TauArr[1] = 20e-6
    TauArr[2] = 50e-6
    TauArr[3] = 0.1e-3
    TauArr[4] = 0.2e-3
    TauArr[5] = 0.5e-3
    TauArr[6] = 1e-3
    TauArr[7] = 2e-3
    TauArr[8] = 5e-3
    TauArr[9] = 10e-3
    TauArr[10] = 20e-3
    TauArr[11] = 50e-3
    TauArr[12] = 100e-3
    TauArr[13] = 200e-3
    TauArr[14] = 500e-3
    TauArr[15] = 1
    TauArr[16] = 2
    TauArr[17] = 5


    global FilterCoeff6, FilterCoeff12, FilterCoeff24

    FilterCoeff6 = [
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=1372713556, b1=635009145, b2=0, a01=1372713556),  # 0 = 10 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=1372713556, b1=635009145, b2=0, a01=1372713556),  # 1 = 20 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=919305445, b1=876971408, b2=0, a01=919305445),  # 2 = 50 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=664667547, b1=970881216, b2=0, a01=664667547),  # 3 = 100 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=475575363, b1=1021082069, b2=0, a01=475575363),  # 4 = 200 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=302991144, b1=1052367125, b2=0, a01=302991144),  # 5 = 500 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=214779510, b1=1063001291, b2=0, a01=214779510),  # 6 = 1 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=152061824, b1=1068358128, b2=0, a01=152061824),  # 7 = 2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=96244676, b1=1071585105, b2=0, a01=96244676),    # 8 = 5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=271272029, b1=1056608163, b2=0, a01=271272029),  # 9 = 10 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=192200497, b1=1065140820, b2=0, a01=192200497),  # 10 = 20 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=121704305, b1=1070293151, b2=0, a01=121704305),  # 11 = 50 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=86092481, b1=1072016103, b2=0, a01=86092481),  # 12 = 100 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=60888799, b1=1072878617, b2=0, a01=60888799),  # 13 = 200 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=38514097, b1=1073396458, b2=0, a01=38514097),  # 14 = 500 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=27234683, b1=1073569127, b2=0, a01=27234683),  # 15 = 1 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=19258219, b1=1073655472, b2=0, a01=19258219),  # 16 = 2 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=12180179, b1=1073707282, b2=0, a01=12180179),  # 17 = 5 s
    ]

    FilterCoeff12 = [
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=922486612, b1=1403686611, b2=528079369, a01=922486612),  # 0 = 10 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=922486612, b1=1403686611, b2=528079369, a01=922486612),  # 1 = 20 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=403500383, b1=1843842168, b2=808008097, a01=403500383),  # 2 = 50 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=208525357, b1=1995058801, b2=931441111, a01=208525357),  # 3 = 100 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=106065233, b1=2071185984, b2=1000063466, a01=106065233),  # 4 = 200 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=42873319, b1=2116954403, b2=1043640550, a01=42873319),  # 5 = 500 us
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=21512385, b1=2132218273, b2=1058584199, a01=21512385),  # 6 = 1 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=10775242, b1=2139850865, b2=1066136074, a01=10775242),  # 7 = 2 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=4314937, b1=2144430524, b2=1070693035, a01=4314937),  # 8 = 5 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=34347054, b1=2123059676, b2=1049592527, a01=34347054),  # 9 = 10 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=17222133, b1=2135271275, b2=1061598509, a01=17222133),  # 10 = 20 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=6900602, b1=2142598655, b2=1068867918, a01=6900602),  # 11 = 50 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=3452323, b1=2145041148, b2=1071302099, a01=3452323),  # 12 = 100 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=1726473, b1=2146262398, b2=1072521268, a01=1726473),  # 13 = 200 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=690465, b1=2146995148, b2=1073253435, a01=690465),  # 14 = 500 ms
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=346784, b1=2147239398, b2=1073497602, a01=346784),  # 15 = 1 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=173392, b1=2147361523, b2=1073619706, a01=173392),  # 16 = 2 s
    TypeFilterCoeff(a20=2147483647, b21=0, b22=0, a201=2147483647,
                  a0=65536, b1=2147434798, b2=1073692975, a01=65536),  # 17 = 5 s
    ]


    FilterCoeff24 = [
    TypeFilterCoeff(a20=1461697133, b21=735702722, b22=159417191, a201=1461697133,
                    a0=1687156405, b1=980162902, b2=569172745, a01=1687156405),   # 0 = 10 us
    TypeFilterCoeff(a20=873375228, b21=1317028142, b22=420885875, a201=873375228,
                    a0=963357230, b1=1602389291, b2=744727611, a01=963357230),    # 1 = 20 us
    TypeFilterCoeff(a20=394837975, b21=1777611073, b22=740166854, a201=394837975,
                    a0=414128430, b1=1955550388, b2=921739568, a01=414128430),    # 2 = 50 us
    TypeFilterCoeff(a20=206272975, b21=1955493668, b22=891658448, a201=206272975,
                    a0=211594686, b1=2057696037, b2=994378579, a01=211594686),    # 3 = 100 us
    TypeFilterCoeff(a20=105490081, b21=2049648376, b22=978497528, a201=105490081,
                    a0=106887729, b1=2104319771, b2=1033238034, a01=106887729),    # 4 = 200 us
    TypeFilterCoeff(a20=42780052, b21=2107897900, b22=1034582187, a201=42780052,
                    a0=43010443, b1=2130657347, b2=1057346236, a01=43010443),      # 5 = 500 us
    TypeFilterCoeff(a20=21489014, b21=2127614667, b22=1053980359, a201=21489014,
                    a0=21547296, b1=2139145719, b2=1065511995, a01=21547296),      # 6 = 1 ms
    TypeFilterCoeff(a20=10769461, b21=2137530052, b22=1063815232, a201=10769461,
                    a0=10784207, b1=2143333678, b2=1069618932, a01=10784207),      # 7 = 2 ms
    TypeFilterCoeff(a20=4313942, b21=2143497614, b22=1069760123, a201=4313942,
                    a0=4316928, b1=2145828242, b2=1072090757, a01=4316928),        # 8 = 5 ms
    TypeFilterCoeff(a20=34287230, b21=2115766421, b22=1042298316, a201=34287230,
                    a0=34435348, b1=2134070555, b2=1060604820, a01=34435348),      # 9 = 10 ms
    TypeFilterCoeff(a20=17207038, b21=2131576246, b22=1057903359, a201=17207038,
                    a0=17244563, b1=2140825437, b2=1067152851, a01=17244563),      # 10 = 20 ms
    TypeFilterCoeff(a20=6898112, b21=2141108937, b22=1067378192, a201=6898112,
                    a0=6904335, b1=2144832063, b2=1071101338, a01=6904335),        # 11 = 50 ms
    TypeFilterCoeff(a20=3451079, b21=2144294331, b22=1070555280, a201=3451079,
                    a0=3454189, b1=2146159813, b2=1072420767, a01=3454189),        # 12 = 100 ms
    TypeFilterCoeff(a20=1726473, b21=2145888498, b22=1072147368, a201=1726473,
                    a0=1727716, b1=2146822221, b2=1073081092, a01=1727716),        # 13 = 200 ms
    TypeFilterCoeff(a20=690465, b21=2146845470, b22=1073103757, a201=690465,
                    a0=693568, b1=2147219195, b2=1073477483, a01=693568),          # 14 = 500 ms
    TypeFilterCoeff(a20=340535, b21=2147164540, b22=1073422743, a201=340535,
                    a0=346784, b1=2147351441, b2=1073609645, a01=346784),          # 15 = 1 s
    TypeFilterCoeff(a20=173392, b21=2147324089, b22=1073582272, a201=173392,
                    a0=185364, b1=2147417549, b2=1073675733, a01=185364),          # 16 = 2 s
    TypeFilterCoeff(a20=65536, b21=2147419823, b22=1073678000, a201=65536,
                    a0=92682, b1=2147457209, b2=1073715387, a01=92682),            # 17 = 5 s
    ]


  def GetPllFreq (self):
    Scale = 2.3283e-3
    AngleStep = self.GetChannel32(-2)    # -2 = AngleStep
    Result = Scale * AngleStep
    return Result


  def SetMyDsp (self, DSPData):
    Buffer = self.TDSPBuffer()      #init buffer

    # Stack-> Memory
    Buffer.Addr = DSPData.Addr
    for i in range(16):  # 0-15
      Buffer.Data[i] = DSPData.Data[i];

    inbuf = bytes(Buffer)
    succ = win32file.DeviceIoControl(self.hDriver,   # handle device
                          IOCTL_SET_MYDSP,     # io control code
                          inbuf,                # in buffer
                          0,                    # out buffer size
                          None)
    return


  def bound (self, Data):
      if (Data > +1e9):
        Data = +1e9
        self.Err += 1
      elif (Data < -1e9):
        Data = -1e9
        self.Err += 1
      return Data


  def SetPID_Analog(self, Channel, InCh, Offset, TI, TD, kP): # boolean;

    self.Err = 0       # no math error
    Result = False     # default settings are impossible
    if not UsbLockin:
      return

    BaseAddr = 0x40    # default Channel 0
    if (Channel == 1):
      BaseAddr = 0x50

    DSPData = self.TDSPBuffer()  #init buffer
    DSPData.Addr = BaseAddr;

    #link to Display or LockinChannel := MainForm.Display[Channel].Channel; or
    # Source 0=IN(ADC) 1=0 10=X, 11=Y, 12=R, 13=Phi
    LockinChannel = InCh

    ScaleIn = HardGain
    if (InCh == 1):
      ScaleIn = 10 / (1 << 29)  # Ch=1<=> 0 input
    if (InCh == 12):
      ScaleIn = ScaleIn/1.646760258*2 # R
    if (InCh == 13):
      ScaleIn = 180 / (1 << 30)       #Phi

    # Offset = Setpoint
    Offset = Offset / ScaleIn
    Offset = self.bound(Offset)

    if (TI == 0):
      #0 <=> inf, so just PD (no PID)
      T0 = 1 / 250E3;
      qdiff =  kP * TD*2/T0;

      q0 = kP/3 / 1.25 + qdiff  # 1.25 ???
      q1 = kP/3 / 1.25
      q2 = kP/3 / 1.25 - qdiff

      p1 = 0
      p2 = 0

    else:
      # calculate parameter
      T0 = 1 / 250E3
      Tf = TD / 10  # alpha = 10  //PID+lowpass

      #"Digital Self-tuning Controllers" eq. 4.36
      tfDivt0 = Tf / T0
      nenner = 2 * tfDivt0 + 1
      kpMalTs = 2 * kP * (Tf + TD) / T0
      kPt0DivtI = kP * T0 / TI
      #kPt0Div2tI = kPt0DivtI / 2

      p1 = (-4 * tfDivt0) / nenner
      p2 = (2 * tfDivt0 - 1) / nenner
      q0 = (kP + kpMalTs + kPt0DivtI / 2 * nenner) / nenner
      q1 = (kPt0DivtI / 2 - 2 * kpMalTs) / nenner
      q2 = (tfDivt0 * (2 * kP - kPt0DivtI) + 2 * kP * TD / T0 + kPt0DivtI / 2 - kP) / nenner


    # Scale Parameters
    AUXScale = ReadRegistryKey('AUXOutScale'+str(Channel))
    ScaleQ = (1 << 26) * AUXScale
    ScaleQ = ScaleQ * (1 << 31)* ScaleIn
    if (InCh == 0):
      ScaleQ = -ScaleQ  # Adc is inverse

    q0 = q0 * ScaleQ
    q1 = q1 * ScaleQ
    q2 = q2 * ScaleQ

    Shift = 0  # additional Gain 1 shl Shift
    while ((abs(q0) > 1e9) or (abs(q1) > 1e9) or (abs(q2) > 1e9)):
      q0 = q0/4
      q1 = q1/4
      q2 = q2/4
      Shift += 1
      if (Shift > 6):
        self.Err += 1

    q0 = self.bound(q0)
    q1 = self.bound(q1)
    q2 = self.bound(q2)

    ScaleP = (1 << 31) -1

    p1_scaled = -round(p1 * ScaleP)
    sendP1 = p1_scaled % (2 ** 32)  # = cardinal in Pascal

    p2_scaled = -round(p2 * ScaleP)
    sendP2 = p2_scaled % (2 ** 32)  # = cardinal in Pascal


    if (self.Err == 0):
      Result = True

    RegShift = Shift | (1 << 18)    # need 1 in bit 18!

    DSPData.Data[0] = LockinChannel  # input  ADC/0/liaX/liaY...
    DSPData.Data[1] = RegShift
    DSPData.Data[2] = round(q0) % (2 ** 32)   #cardinal(round(Q0))
    DSPData.Data[3] = round(q1) % (2 ** 32)   #cardinal(round(Q1))
    DSPData.Data[4] = round(q2) % (2 ** 32)   #cardinal(round(Q2))
    DSPData.Data[5] = sendP1
    DSPData.Data[6] = sendP2
    DSPData.Data[7] = -536870000  #Max, const. just depend on HW, don't change
    DSPData.Data[8] = round(Offset) % (2 ** 32)  #Cardinal(round(offset))

    self.SetMyDsp(DSPData)
    return Result



  ####################### FROM EXE? #########################

  #change in timebase resets x-axis
  def RestartXAxis(self):
    # set timebase to 0 -> because driver wants to keep old x-axis values
    self.SetLockInTimeBase(0)

  def OsziInit(self, timeBase):
    IdleCounts = 0
    try:
      IdleCounts = round(self.IntFreq * timeBase)-1;
      #print('idlecounts: '+str(IdleCounts))
    except:
      print('Error timebase')

    if (IdleCounts < 0):
      IdleCounts = 0

    DataArray = [0]*5
    DataArray[0] = IdleCounts  # TimeBase idlecounts between points
    DataArray[1] = 1     #
    DataArray[2] = 0     # don't care
    DataArray[3] = 0     # don't care
    DataArray[4] = 0     # don't care
    inbuf = struct.pack('l'*5, *DataArray)      # l=long
    win32file.DeviceIoControl(self.hDriver,     # handle device
                          IOCTL_INIT_OSZI2,     # io control code
                          inbuf,                # in buffer
                          0,                    # out buffer size
                          None)                 # overlapped

    if (self.IntFreq>1):
      Result = (IdleCounts+1)/self.IntFreq;

    return Result


  def GetOszi(self):

    getchannels = [0,3,4]  # 0=xaxis, 3=X, 4=Y
    for i in getchannels:
        inbuf = struct.pack("l", i)     #l = long
        outbuf = win32file.DeviceIoControl(self.hDriver, # handle device
                          IOCTL_GET_OSZI2,      # io control code
                          inbuf,                # in buffer
                          4096,                 # out buffer (or size)
                          None)                 # overlapped
        print(len(outbuf))                      # actual read buffer size
        D2 = struct.unpack_from("l"*round(len(outbuf)/4), outbuf) # unpack buffer

        # usb lockin buffer is filled with old data points
        # so discard the first data points
        if (self.OsziNeverUsed < 0):
          self.myplotarr.clear()
          self.myplotarr = [[] for _ in range(5)]
        else:
          for j in range(len(D2)) :
            self.myplotarr[i].append(D2[j])  # append data to array for plot

    self.OsziNeverUsed = 0

    return self.myplotarr

