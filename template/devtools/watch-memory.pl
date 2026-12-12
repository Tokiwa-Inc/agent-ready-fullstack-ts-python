#!/usr/bin/perl
use strict;
use warnings;
use Errno;
use POSIX qw(WNOHANG);

my $SAMPLE_SECONDS = 0.5;
my $CGROUP_ROOT = $ENV{WATCH_MEMORY_CGROUP_ROOT} // "/sys/fs/cgroup";
my $OWN_CGROUPS = $ENV{WATCH_MEMORY_OWN_CGROUPS} // "/proc/self/cgroup";
my $PROC_ROOT = $ENV{WATCH_MEMORY_PROC_ROOT} // "/proc";

my ($record, @command) = @ARGV;
@command or die "usage: watch-memory.pl RECORD COMMAND [ARGUMENT...]\n";

my ($source, $sample, $before);
if (defined smaps_anon_kib("$PROC_ROOT/self/smaps_rollup")) {
    $source = "pss";
    $sample = sub { pss_anon_kib_of_the_tree($_[0]) };
    $before = 0;
} elsif (defined(my $cgroup = cgroup_counter())) {
    $source = "cgroup";
    $sample = sub { $cgroup->() - $before };
    $before = $cgroup->();
} else {
    $source = "rss";
    $sample = sub { resident_kib_of_the_tree($_[0]) };
    $before = 0;
}
tree_of($$);

my $pid = fork() // die "watch-memory: cannot fork: $!\n";
if ($pid == 0) {
    exec { $command[0] } @command;
    die "watch-memory: cannot run $command[0]: $!\n";
}

for my $signal (qw(HUP INT TERM)) {
    $SIG{$signal} = sub { kill $signal, $pid };
}

my $peak = 0;
while (waitpid($pid, WNOHANG) == 0) {
    my $held = eval { $sample->($pid) } // stop_and_die($@);
    $peak = $held if $held > $peak;
    select(undef, undef, undef, $SAMPLE_SECONDS);
}
my $status = $?;

for my $written ([$record, int($peak / 1024)], ["$record.source", $source]) {
    my ($file, $line) = @$written;
    open(my $out, ">", $file) or die "watch-memory: cannot write $file: $!\n";
    print {$out} "$line\n";
    close($out) or die "watch-memory: cannot write $file: $!\n";
}

exit($status & 127 ? 128 + ($status & 127) : $status >> 8);

sub stop_and_die {
    my ($why) = @_;
    kill "TERM", $pid;
    die $why;
}

sub cgroup_counter {
    my %path;
    if (open(my $own, "<", $OWN_CGROUPS)) {
        while (my $line = <$own>) {
            chomp $line;
            my (undef, $controllers, $where) = split /:/, $line, 3;
            $path{v2} = $where if $controllers eq "";
            $path{v1} = $where if grep { $_ eq "memory" } split /,/, $controllers;
        }
        close($own);
    }
    $path{v2} //= "" if -e "$CGROUP_ROOT/memory.stat";
    $path{v1} //= "" if -d "$CGROUP_ROOT/memory";
    if (defined $path{v2}) {
        my $stat = "$CGROUP_ROOT$path{v2}/memory.stat";
        return sub { stat_kib($stat, "anon") } if defined stat_kib($stat, "anon");
    }
    if (defined $path{v1}) {
        my $directory = "$CGROUP_ROOT/memory$path{v1}";
        for my $key (qw(total_rss rss)) {
            return sub { stat_kib("$directory/memory.stat", $key) }
                if defined stat_kib("$directory/memory.stat", $key);
        }
        my $usage = "$directory/memory.usage_in_bytes";
        return sub { usage_kib($usage) } if defined usage_kib($usage);
    }
    return undef;
}

sub stat_kib {
    my ($file, $key) = @_;
    open(my $stat, "<", $file) or return undef;
    while (my $line = <$stat>) {
        my ($name, $bytes) = split " ", $line;
        if ($name eq $key) {
            close($stat);
            return int($bytes / 1024);
        }
    }
    close($stat);
    return undef;
}

sub usage_kib {
    my ($file) = @_;
    open(my $usage, "<", $file) or return undef;
    my $bytes = <$usage>;
    close($usage);
    return defined $bytes && $bytes =~ /^(\d+)/ ? int($1 / 1024) : undef;
}

sub smaps_anon_kib {
    my ($file) = @_;
    open(my $smaps, "<", $file) or return undef;
    while (my $line = <$smaps>) {
        if ($line =~ /^Pss_Anon:\s+(\d+)\s+kB/) {
            close($smaps);
            return int($1);
        }
    }
    close($smaps);
    return undef;
}

sub tree_of {
    my ($root) = @_;
    open(my $ps, "-|", "ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "rss=")
        or die "watch-memory: cannot run ps: $!\n";
    my (%children, %resident);
    while (my $line = <$ps>) {
        my ($process, $parent, $kib) = split " ", $line;
        push @{ $children{$parent} }, $process;
        $resident{$process} = $kib;
    }
    close($ps) or die "watch-memory: ps failed with status $?\n";
    exists $resident{$root} or die "watch-memory: ps does not list process $root\n";
    my @tree;
    my @queue = ($root);
    while (defined(my $process = shift @queue)) {
        push @tree, $process;
        push @queue, @{ $children{$process} // [] };
    }
    return (\@tree, \%resident);
}

sub resident_kib_of_the_tree {
    my ($root) = @_;
    my ($tree, $resident) = tree_of($root);
    my $sum = 0;
    $sum += $resident->{$_} for @$tree;
    return $sum;
}

sub pss_anon_kib_of_the_tree {
    my ($root) = @_;
    my ($tree) = tree_of($root);
    my $sum = 0;
    for my $process (@$tree) {
        my $file = "$PROC_ROOT/$process/smaps_rollup";
        my $smaps;
        if (!open($smaps, "<", $file)) {
            next if $!{ENOENT} || $!{ESRCH};
            die "watch-memory: cannot read $file: $!\n";
        }
        while (my $line = <$smaps>) {
            if ($line =~ /^Pss_Anon:\s+(\d+)\s+kB/) {
                $sum += int($1);
                last;
            }
        }
        close($smaps);
    }
    return $sum;
}
