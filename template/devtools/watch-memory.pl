#!/usr/bin/perl
use strict;
use warnings;
use Errno;
use POSIX qw(WNOHANG);

my $SAMPLE_SECONDS = 0.5;
my $PROC_ROOT = $ENV{WATCH_MEMORY_PROC_ROOT} // "/proc";
my @PER_PROCESS = (
    [ "pss", "smaps_rollup", "Pss_Anon" ],
    [ "anonymous", "smaps", "Anonymous" ],
);

my ($record, @command) = @ARGV;
@command or die "usage: watch-memory.pl RECORD COMMAND [ARGUMENT...]\n";

my ($source, $held_by_the_tree_of) = counter();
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
    my $held = eval { $held_by_the_tree_of->($pid) } // stop_and_die($@);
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

sub counter {
    for my $way (@PER_PROCESS) {
        my ($name, $file, $field) = @$way;
        next unless defined kib_in("$PROC_ROOT/self/$file", $field);
        my $held_by_the_tree_of = sub {
            my %tree = tree_of($_[0]);
            my $sum = 0;
            $sum += kib_in("$PROC_ROOT/$_/$file", $field) // 0 for keys %tree;
            return $sum;
        };
        return ($name, $held_by_the_tree_of);
    }
    return ("rss", \&resident_kib_of_the_tree);
}

sub kib_in {
    my ($file, $field) = @_;
    my $lines;
    if (!open($lines, "<", $file)) {
        return undef if $!{ENOENT} || $!{ESRCH};
        die "watch-memory: cannot read $file: $!\n";
    }
    my $sum;
    while (my $line = <$lines>) {
        $sum += $1 if $line =~ /^$field:\s+(\d+) kB$/;
    }
    close($lines);
    return $sum;
}

sub tree_of {
    my ($root) = @_;
    open(my $ps, "-|", "ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "rss=")
        or die "watch-memory: cannot run ps: $!\n";
    my (%children, %resident);
    while (my $line = <$ps>) {
        my ($process, $parent, $kib) = split " ", $line;
        next if $process == 0;
        push @{ $children{$parent} }, $process;
        $resident{$process} = $kib;
    }
    close($ps) or die "watch-memory: ps failed with status $?\n";
    exists $resident{$root} or die "watch-memory: ps does not list process $root\n";
    my %tree;
    my @queue = ($root);
    while (defined(my $process = shift @queue)) {
        next if exists $tree{$process};
        $tree{$process} = $resident{$process};
        push @queue, @{ $children{$process} // [] };
    }
    return %tree;
}

sub resident_kib_of_the_tree {
    my %tree = tree_of($_[0]);
    my $sum = 0;
    $sum += $_ for values %tree;
    return $sum;
}
