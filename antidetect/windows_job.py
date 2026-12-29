import ctypes
from ctypes import wintypes
from functools import lru_cache

# https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information
EXTENDED_LIMIT_INFORMATION = 9
LIMIT_KILL_ON_JOB_CLOSE = 0x2000
PROCESS_SET_QUOTA_AND_TERMINATE = 0x0101


class BasicLimits(ctypes.Structure):
    """
    JOBOBJECT_BASIC_LIMIT_INFORMATION of Windows.
    """
    _fields_ = (
        ('per_process_user_time', wintypes.LARGE_INTEGER),
        ('per_job_user_time', wintypes.LARGE_INTEGER),
        ('limit_flags', wintypes.DWORD),
        ('minimum_working_set_size', ctypes.c_size_t),
        ('maximum_working_set_size', ctypes.c_size_t),
        ('active_process_limit', wintypes.DWORD),
        ('affinity', ctypes.c_size_t),
        ('priority_class', wintypes.DWORD),
        ('scheduling_class', wintypes.DWORD),
    )


class ExtendedLimits(ctypes.Structure):
    """
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION of Windows.
    """
    _fields_ = (
        ('basic_limits', BasicLimits),
        ('io_counters', ctypes.c_ulonglong * 6),
        ('process_memory_limit', ctypes.c_size_t),
        ('job_memory_limit', ctypes.c_size_t),
        ('peak_process_memory_used', ctypes.c_size_t),
        ('peak_job_memory_used', ctypes.c_size_t),
    )


class ProcessJob:
    """
    Job of Windows whose programs end together with this one, also when it is killed.
    """

    def __init__(self):
        self.kernel: ctypes.WinDLL = ctypes.WinDLL(
            'kernel32',
            use_last_error=True,
        )
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.OpenProcess.argtypes = (
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        )
        self.kernel.AssignProcessToJobObject.argtypes = (
            wintypes.HANDLE,
            wintypes.HANDLE,
        )
        self.kernel.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle: int | None = self.kernel.CreateJobObjectW(None, None)
        limits: ExtendedLimits = ExtendedLimits()
        limits.basic_limits.limit_flags = LIMIT_KILL_ON_JOB_CLOSE
        self._check(
            self.handle and self.kernel.SetInformationJobObject(
                self.handle,
                EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ),
        )

    @staticmethod
    @lru_cache(maxsize=1)
    def shared() -> 'ProcessJob':
        """
        Return the one job of this process.
        """
        return ProcessJob()

    @staticmethod
    def _check(is_done: object):
        """
        Raise the last error of Windows after a call that has failed.
        """
        if not is_done:
            raise ctypes.WinError(ctypes.get_last_error())

    def add(self, process_id: int):
        """
        Put a program into the job.
        """
        process: int | None = self.kernel.OpenProcess(
            PROCESS_SET_QUOTA_AND_TERMINATE,
            0,
            process_id,
        )
        self._check(process)
        try:
            is_added: int = self.kernel.AssignProcessToJobObject(
                self.handle,
                process,
            )
            self._check(is_added)

        finally:
            self.kernel.CloseHandle(process)
