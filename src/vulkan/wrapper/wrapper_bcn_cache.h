/* SPDX-License-Identifier: MIT
 * Private disk cache for decoded, tightly packed BC textures. */
#pragma once

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

struct bcn_disk_cache {
   int dir;
   uint64_t limit, reserve, used;
   struct timespec modified;
   bool counted;
};

struct bcn_disk_entry {
   char name[21];
   time_t time;
   uint64_t size;
};

static int
bcn_oldest_first(const void *a, const void *b)
{
   const struct bcn_disk_entry *x = a, *y = b;
   if (x->time == y->time)
      return strcmp(x->name, y->name);
   return x->time < y->time ? -1 : 1;
}

/* Called under an exclusive directory lock. Recount after other writers
 * change the directory. Evict in batches to amortize directory scans. */
static bool
bcn_make_room(struct bcn_disk_cache *c, uint64_t bytes)
{
   struct stat st;
   if (fstat(c->dir, &st))
      return false;
   if (c->counted && c->modified.tv_sec == st.st_mtim.tv_sec &&
       c->modified.tv_nsec == st.st_mtim.tv_nsec && c->used <= c->limit - bytes)
      return true;

   c->counted = false;
   int fd = openat(c->dir, ".", O_DIRECTORY | O_RDONLY | O_CLOEXEC);
   if (fd < 0)
      return false;
   DIR *dir = fdopendir(fd);
   if (!dir) {
      close(fd);
      return false;
   }

   bool ok = false;
   struct bcn_disk_entry *entries = NULL;
   size_t n = 0, cap = 0;
   c->used = 0;
   for (;;) {
      errno = 0;
      struct dirent *entry = readdir(dir);
      if (!entry) {
         if (errno)
            goto done;
         break;
      }
      const char *name = entry->d_name;
      if (strspn(name, "0123456789abcdef") != 16 || strcmp(name + 16, ".bcn"))
         continue;
      if (fstatat(c->dir, name, &st, AT_SYMLINK_NOFOLLOW))
         goto done;
      if (!S_ISREG(st.st_mode))
         continue;
      if (n == cap) {
         cap = cap ? cap * 2 : 128;
         void *tmp = realloc(entries, cap * sizeof(*entries));
         if (!tmp)
            goto done;
         entries = tmp;
      }
      memcpy(entries[n].name, name, sizeof(entries[n].name));
      entries[n].time = st.st_mtime;
      entries[n].size = st.st_size;
      c->used += entries[n++].size;
   }
   if (c->used > c->limit - bytes) {
      uint64_t target = (c->limit - bytes) * 7 / 8;
      qsort(entries, n, sizeof(*entries), bcn_oldest_first);
      for (size_t i = 0; i < n && c->used > target; ++i) {
         if (!unlinkat(c->dir, entries[i].name, 0))
            c->used -= entries[i].size;
      }
   }
   ok = c->used <= c->limit - bytes;
done:
   free(entries);
   closedir(dir);
   return ok;
}

static bool
bcn_cache_load(int dir, const char *name, void *dst, size_t size)
{
   int fd = openat(dir, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
   if (fd < 0)
      return false;
   struct stat st;
   uint64_t hash;
   if (fstat(fd, &st) || !S_ISREG(st.st_mode) ||
       (uint64_t)st.st_size != sizeof(hash) + size) {
      close(fd);
      return false;
   }
   FILE *fp = fdopen(fd, "rb");
   if (!fp) {
      close(fd);
      return false;
   }
   bool ok = fread(&hash, sizeof(hash), 1, fp) == 1 &&
             fread(dst, 1, size, fp) == size &&
             hash == XXH64(dst, size, XXH64(name, 16, 0));
   fclose(fp);
   return ok;
}

static bool
bcn_cache_store(struct bcn_disk_cache *c, const char *name,
                const void *src, size_t size)
{
   static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
   const uint64_t bytes = sizeof(uint64_t) + (uint64_t)size;
   if (bytes > c->limit || bytes < size || pthread_mutex_trylock(&lock))
      return false;

   /* Avoid blocking render threads on concurrent writers. flock is per
    * open file description, hence the separate in-process mutex above. */
   bool ok = false;
   if (flock(c->dir, LOCK_EX | LOCK_NB))
      goto unlock;
   const char *tmp = ".pending";
   unlinkat(c->dir, tmp, 0);
   struct statvfs fs;
   if (fstatvfs(c->dir, &fs) || !fs.f_frsize ||
       (uint64_t)fs.f_bavail * fs.f_frsize < c->reserve + bytes)
      goto out;
   struct stat old;
   bool replacing = !fstatat(c->dir, name, &old, AT_SYMLINK_NOFOLLOW);
   if (replacing)
      c->counted = false;
   if (!bcn_make_room(c, bytes))
      goto out;
   c->counted = false;

   int fd = openat(c->dir, tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
   if (fd < 0)
      goto out;
   FILE *fp = fdopen(fd, "wb");
   if (fp) {
      uint64_t hash = XXH64(src, size, XXH64(name, 16, 0));
      ok = fwrite(&hash, sizeof(hash), 1, fp) == 1 &&
           fwrite(src, 1, size, fp) == size;
      if (fclose(fp))
         ok = false;
   } else {
      close(fd);
   }
   if (!ok || renameat(c->dir, tmp, c->dir, name)) {
      ok = false;
      unlinkat(c->dir, tmp, 0);
   } else if (!replacing && !fstat(c->dir, &old)) {
      c->used += bytes;
      c->modified = old.st_mtim;
      c->counted = true;
   }
out:
   flock(c->dir, LOCK_UN);
unlock:
   pthread_mutex_unlock(&lock);
   return ok;
}
