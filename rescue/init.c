// Single-purpose RAM init. There is no command parser or on-disk root.
#define _GNU_SOURCE
#include "storage.h"
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <linux/reboot.h>
#include <termios.h>
#include <signal.h>
#include <errno.h>
#include <glob.h>
#include <sys/wait.h>

static void restart(void) {
    syscall(SYS_reboot,LINUX_REBOOT_MAGIC1,LINUX_REBOOT_MAGIC2,LINUX_REBOOT_CMD_RESTART2,"bootloader");
    reboot(RB_AUTOBOOT);
    for (;;) pause();
}

static int put(const char *path, const char *value) {
    int fd=open(path,O_WRONLY);
    if (fd<0) return 0;
    int ok=write(fd,value,strlen(value))==(ssize_t)strlen(value);
    close(fd);
    return ok;
}

static int usb(void) {
    NEED(!chdir("/sys/kernel/config/usb_gadget"));
    NEED(!mkdir("rescue",0700) && !chdir("rescue"));
    NEED(put("idVendor","0x1d6b") && put("idProduct","0x0104"));
    NEED(put("bDeviceClass","2") && put("bDeviceSubClass","2") && put("bDeviceProtocol","1"));
    NEED(!mkdir("strings/0x409",0700));
    NEED(put("strings/0x409/serialnumber","LIUQINRO01"));
    NEED(put("strings/0x409/manufacturer","Linux") && put("strings/0x409/product","liuqin RAM read-only"));
    NEED(!mkdir("configs/c.1",0700) && !mkdir("functions/acm.usb0",0700));
    NEED(!symlink("/sys/kernel/config/usb_gadget/rescue/functions/acm.usb0","configs/c.1/acm.usb0"));
    for (int i=0;i<20;i++) {
        glob_t udc={0},roles={0};
        if (!glob("/sys/class/udc/*",0,NULL,&udc) && udc.gl_pathc==1) {
            int ok=put("UDC",strrchr(udc.gl_pathv[0],'/')+1);
            globfree(&udc);
            if (ok) return 0;
        } else globfree(&udc);
        if (!glob("/sys/class/usb_role/*/role",0,NULL,&roles))
            for (size_t j=0;j<roles.gl_pathc;j++) put(roles.gl_pathv[j],"device");
        globfree(&roles);
        usleep(500000);
    }
    return __LINE__;
}

static int report(int status) {
    int fd=open("/dev/ttyGS0",O_RDWR|O_NOCTTY|O_NONBLOCK);
    NEED(fd>=0);
    struct termios t;
    NEED(!tcgetattr(fd,&t));
    cfmakeraw(&t);
    t.c_cflag|=CLOCAL;
    NEED(!tcsetattr(fd,TCSANOW,&t));
    char line[1536];
    int n=snprintf(line,sizeof(line),"\nLQRO1 %d %s %d %d %s",status,gear,parts,errors,letters);
    if (!status) {
        for (int i=0;i<6;i++) for (int j=0;j<2;j++) {
            line[n++]=' ';
            for (int k=0;k<32;k++) n+=sprintf(line+n,"%02x",hashes[i][j][k]);
        }
    }
    line[n++]='\n';
    // Repeated, bounded lines let a host join late. Ignore all input.
    for (int i=0;i<80;i++) {
        if (!status && check_ro()) break;
        ssize_t sent=write(fd,line,n);
        if (sent<0 && errno==EIO) break;
        // A short write cannot pass the receiver's complete-frame and repeat checks.
        sleep(1);
    }
    close(fd);
    return 0;
}

static int worker(void) {
    NEED(!mount("proc","/proc","proc",0,NULL));
    NEED(!mount("sysfs","/sys","sysfs",0,NULL));
    NEED(!mount("devtmpfs","/dev","devtmpfs",0,NULL));
    NEED(!mount("configfs","/sys/kernel/config","configfs",0,NULL));
    int status=probe();
    int rc=usb();
    dprintf(1,"liuqin RAM rescue: UFS=%d USB=%d. Returning to bootloader automatically.\n",status,rc);
    if (rc) return rc;
    return report(status);
}

int main(void) {
    if (getpid()!=1) return 1;
    pid_t child=fork();
    if (!child) { int rc=worker(); if (rc) sleep(8); _exit(rc); }
    if (child>0) for (int i=0;i<120;i++) {
        if (waitpid(child,NULL,WNOHANG)==child) break;
        sleep(1);
    }
    restart();
    return 1;
}
