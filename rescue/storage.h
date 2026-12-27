// Only reads whole disks opened O_RDONLY. Never opens a filesystem or partition.
#pragma once
#include <linux/fs.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <dirent.h>
#include <limits.h>
#include <errno.h>

void digest256(const unsigned char *, size_t, unsigned char *);
static const unsigned blocks[] = {30491648,4096,4096,8192,713728,8192};
static const char model[] = "KLUDG4UHGC-B0E1";
static int disks[6] = {-1,-1,-1,-1,-1,-1};
static char letters[7];
static unsigned char hashes[6][2][32];
static char gear[64] = "unknown";
static int parts, errors;
#define B 4096
#define NEED(test) do { if (!(test)) return __LINE__; } while (0)

static int text(const char *path, char *buf, size_t size) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0;
    ssize_t n = read(fd,buf,size-1);
    close(fd);
    if (n <= 0 || n == (ssize_t)size-1) return 0;
    while (n && (buf[n-1]==' ' || buf[n-1]=='\n')) --n;
    buf[n]=0;
    return n>0;
}

static int is_read_only(int fd) {
    int ro = 0;
    return ioctl(fd,BLKROGET,&ro)==0 && ro==1;
}

// Discover by SCSI LUN, not by sd letter. Hold all descriptors until reboot.
static int discover(void) {
    char path[128],buf[PATH_MAX];
    for (int i=0;i<6;i++) {
        if (disks[i]>=0) { close(disks[i]); disks[i]=-1; }
    }
    for (char dev='a';dev<='f';dev++) {
        snprintf(path,sizeof(path),"/sys/block/sd%c/device",dev);
        NEED(realpath(path,buf) && strstr(buf,"/1d84000.ufshc/"));
        char *last=strrchr(buf,':');
        NEED(last && last[1]>='0' && last[1]<='5' && !last[2]);
        unsigned lun=last[1]-'0';
        NEED(disks[lun]<0);
        snprintf(path,sizeof(path),"/sys/block/sd%c/device/model",dev);
        NEED(text(path,buf,sizeof(buf)) && !strcmp(buf,model));
        snprintf(path,sizeof(path),"/dev/sd%c",dev);
        int fd=disks[lun]=open(path,O_RDONLY|O_DIRECT);
        int yes=1, bs=0;
        unsigned long long bytes=0;
        NEED(fd>=0 && ioctl(fd,BLKROSET,&yes)==0 && is_read_only(fd));
        NEED(ioctl(fd,BLKSSZGET,&bs)==0 && bs==B);
        NEED(ioctl(fd,BLKGETSIZE64,&bytes)==0 && bytes==(unsigned long long)blocks[lun]*B);
        letters[lun]=dev;
    }
    return 0;
}

static int check_ro(void) {
    for (int i=0;i<6;i++) NEED(is_read_only(disks[i]));
    DIR *dir=opendir("/sys/class/block");
    NEED(dir);
    struct dirent *e;
    int count=0,ok=1;
    for (;;) {
        errno=0;
        if (!(e=readdir(dir))) {
            if (errno) ok=0;
            break;
        }
        const char *n=e->d_name;
        if (strncmp(n,"sd",2)) continue;
        char p[320],v[16];
        snprintf(p,sizeof(p),"/sys/class/block/%s/ro",n);
        if (!n[2] || !strchr(letters,n[2]) || !text(p,v,sizeof(v)) || strcmp(v,"1")) ok=0;
        count++;
    }
    closedir(dir);
    parts=count-6;
    NEED(ok && count>=6);
    return 0;
}

// No read-ahead into userdata. The last usable LBA is immediately before the tail.
static int tables(int second) {
    static _Alignas(65536) unsigned char window[6*B];
    NEED(!check_ro());
    for (int i=0;i<6;i++) for (int end=0;end<=1;end++) {
        ssize_t len=(end?5:6)*B;
        off_t pos=end?((off_t)blocks[i]-5)*B:0;
        unsigned char hash[32];
        NEED(pread(disks[i],window,len,pos)==len);
        digest256(window,len,hash);
        if (second) { NEED(!memcmp(hashes[i][end],hash,32)); }
        else memcpy(hashes[i][end],hash,32);
    }
    NEED(!check_ro());
    return 0;
}

static int io_errors(void) {
    int total=0;
    for (int i=0;i<6;i++) {
        char path[100],buf[64],*end=NULL;
        snprintf(path,sizeof(path),"/sys/block/sd%c/device/ioerr_cnt",letters[i]);
        if (!text(path,buf,sizeof(buf))) return -1;
        unsigned long count=strtoul(buf,&end,0);
        if (*end || count>1000000) return -1;
        total+=(int)count;
    }
    return total;
}

static int probe(void) {
    char buf[8192];
    NEED(text("/sys/firmware/devicetree/base/compatible",buf,sizeof(buf)) && !strcmp(buf,"xiaomi,liuqin"));
    NEED(text("/proc/cmdline",buf,sizeof(buf)) && strstr(buf,"qcom_q6v5_pas.slpi_auto_boot=0"));
    int status=1;
    for (int i=0;i<40 && status;i++) { usleep(500000); status=discover(); }
    if (status) return status;
    sleep(2);
    text("/sys/bus/platform/devices/1d84000.ufshc/power_info/gear",gear,sizeof(gear));
    NEED(!strcmp(gear,"HS_GEAR3"));
    int initial=io_errors();
    NEED(initial>=0);
    status=tables(0);
    if (status) return status;
    sleep(3);
    status=tables(1);
    if (status) return status;
    errors=io_errors()-initial;
    NEED(errors==0);
    return 0;
}
